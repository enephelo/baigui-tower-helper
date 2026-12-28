# -*- coding: utf-8 -*-
"""爬塔状态机主循环。

循环节奏：截取客户区 → 识别当前状态 → 执行一个动作 → 按状态休眠随机间隔。
不用固定 sleep 盲等；每个状态有自己的轮询区间。

兜底优先级高于业务：先处理弹窗/耗尽提示，再走状态机；
任何“看不懂”或“卡住”的情况一律停下叫人，不猜、不绕。

对外接口（GUI 用）：
  bot = TowerBot(cfg, window, matcher, notifier, logger, on_event=callback)
  bot.run(max_runs=..., max_minutes=...)
  bot.request_stop()          # 线程安全，下一轮循环安全退出
  bot.result                  # 结束后 {"code", "normal", "runs", "elapsed", "message"}
"""

from __future__ import annotations

import random
import threading
import time
from enum import Enum
from typing import Callable

from .config import poll_range
from .matcher import TemplateMatcher
from .notify import Notifier
from .winio import GameWindow, WindowLostError, diff_ratio


class State(str, Enum):
    INIT = "初始化"
    PREPARE = "准备界面"
    BATTLE = "战斗中"
    RESULT = "结算界面"
    UNKNOWN = "未知界面"
    PAUSED = "已暂停"
    DONE = "已停止"


class EndCode(str, Enum):
    """结束原因。GUI 只对 NORMAL_ENDINGS 里的原因允许自动关机。"""

    COMPLETED_RUNS = "completed_runs"        # 达到目标局数
    COMPLETED_DURATION = "completed_duration"  # 达到时长上限
    TICKET_EMPTY = "ticket_empty"            # 门票用尽
    STAMINA_EMPTY = "stamina_empty"          # 体力用尽
    USER_STOP = "user_stop"                  # 用户点停止
    STALL = "stall"                          # 状态长时间无变化
    UNKNOWN = "unknown"                      # 长时间识别不到已知界面
    DEAD_CLICKS = "dead_clicks"              # 连续点击无效
    WINDOW_LOST = "window_lost"              # 窗口失联
    ERROR = "error"                          # 其它异常


NORMAL_ENDINGS = frozenset({
    EndCode.COMPLETED_RUNS,
    EndCode.COMPLETED_DURATION,
    EndCode.TICKET_EMPTY,
    EndCode.STAMINA_EMPTY,
})


def _mmss(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class TowerBot:
    def __init__(self, cfg: dict, window: GameWindow, matcher: TemplateMatcher,
                 notifier: Notifier, logger, on_event: Callable[[dict], None] | None = None):
        self.cfg = cfg
        self.window = window
        self.matcher = matcher
        self.notifier = notifier
        self.log = logger
        self.on_event = on_event

        flow = cfg.get("flow") or {}
        self.flow = flow
        self.max_runs = int(flow.get("max_runs", 0) or 0)
        self.max_minutes = float(flow.get("max_minutes", 0) or 0)
        self.duration_stop_after_run = bool(flow.get("duration_stop_after_run", True))
        self.stall_timeout = float(flow.get("stall_timeout", 120))
        self.unknown_timeout = float(flow.get("unknown_pause_after", 30))
        # 过场动画会短暂进「未知界面」：连续超过这个秒数才记一条 WARNING，1~2 秒切屏保持静默
        self.unknown_log_after = float(flow.get("unknown_log_after", 3.0) or 0)
        self.unknown_save_after = float((cfg.get("capture") or {}).get("unknown_save_after", 5.0))
        self.max_dead_clicks = int(flow.get("max_dead_clicks", 6))
        self.challenge_cooldown = float(flow.get("challenge_cooldown", 3.0))
        self.buff_action = str(flow.get("buff_choice_action", "disabled"))
        self.chest_action = str(flow.get("chest_action", "disabled"))

        self.state = State.INIT
        self.runs_done = 0
        self.durations: list[float] = []

        self.run_active = False
        self.saw_battle = False
        self.run_start = 0.0
        self.started_at = 0.0
        self.time_limit_hit = False

        self.last_change = time.time()
        self.unknown_since: float | None = None
        self.dead_clicks = 0
        self.last_challenge_click = 0.0
        self._last_detail = ""
        self.last_scores: dict[str, float] = {}
        self.result: dict | None = None

        self._unknown_saved = False
        self._unknown_warned = False
        self._last_score_at = 0.0
        self._stop = threading.Event()

    # ================================================== 对外
    def request_stop(self) -> None:
        """线程安全：通知主循环在下一次检查点安全退出（不强杀线程）。"""
        self._stop.set()

    @property
    def stop_requested(self) -> bool:
        return self._stop.is_set()

    def run(self, max_runs: int | None = None, max_minutes: float | None = None,
            dry_run: bool = False) -> int:
        if max_runs:
            self.max_runs = int(max_runs)
        if max_minutes is not None:
            self.max_minutes = max(0.0, float(max_minutes))
        self._banner()

        if dry_run:
            return self._run_dry()

        self.started_at = time.time()
        self.state = State.UNKNOWN
        self.last_change = self.started_at
        try:
            while not self._stop.is_set():
                frame = self.window.capture()
                self.matcher.set_frame(frame)
                self._tick()
                if self.state in (State.DONE, State.PAUSED):
                    break
                if self._stop.wait(self._interval()):  # 用 Event.wait 代替 sleep：停止能立即响应
                    break
        except KeyboardInterrupt:
            self.window.save_scene("interrupted")
            self.log.info("收到 Ctrl+C，已停止（已完成 %d 局）", self.runs_done)
            return 130
        except WindowLostError as exc:
            self._pause(f"窗口失联：{exc}", "游戏窗口被关闭、最小化，或客户区取不到。", EndCode.WINDOW_LOST)
            return 1

        if self._stop.is_set() and self.state not in (State.DONE, State.PAUSED):
            self._user_stop()

        normal = bool(self.result and self.result.get("normal"))
        return 0 if normal else 1

    def status(self) -> dict:
        now = time.time()
        return {
            "state": self.state.value,
            "detail": self._last_detail,
            "runs": self.runs_done,
            "max_runs": self.max_runs,
            "run_elapsed": (now - self.run_start) if self.run_active else 0.0,
            "total_elapsed": (now - self.started_at) if self.started_at else 0.0,
            "max_minutes": self.max_minutes,
            "time_limit_hit": self.time_limit_hit,
            "scores": dict(self.last_scores),
            "thresholds": {name: self.matcher.threshold(name) for name in self.matcher.templates},
            "dry_run": False,
        }

    # ================================================== 主循环
    def _tick(self) -> None:
        try:
            self._tick_once(time.time())
        finally:
            self._emit_status()

    def _tick_once(self, now: float) -> None:
        # 0) 时长上限：到了以后默认“打完当前这局再停”，也可配置立即停
        if self.max_minutes and not self.time_limit_hit:
            if now - self.started_at >= self.max_minutes * 60:
                self.time_limit_hit = True
                self.log.warning("已运行 %.1f 分钟，达到时长上限", self.max_minutes)
        if self.time_limit_hit and (not self.run_active or not self.duration_stop_after_run):
            self._finish(EndCode.COMPLETED_DURATION, f"已达到时长上限 {self.max_minutes:g} 分钟")
            return

        # 1) 兜底：弹窗 / 门票体力耗尽 / 活动特殊界面
        if self._handle_interrupts(now):
            return

        # 2) 识别
        detected, detail = self._detect()
        self._last_detail = detail

        if detected is None:
            self._handle_unknown(now)
            return
        self.unknown_since = None
        self._unknown_warned = False

        # 3) 状态切换（含局数统计）
        if detected is not self.state:
            self._switch(detected, now)

        # 4) 当前状态的动作
        if self.state is State.DONE:
            return
        self._act(detected, now)

        # 5) 卡死兜底
        if now - self.last_change > self.stall_timeout:
            self._pause(
                f"状态「{self.state.value}」已 {int(now - self.last_change)} 秒无变化",
                "可能是掉线、动画卡住或界面未加载。已在原地停下，请人工确认。\n\n"
                f"最后识别：{self._last_detail}",
                EndCode.STALL,
            )

    def _interval(self) -> float:
        key = {
            State.BATTLE: "battle_poll",
            State.RESULT: "result_poll",
            State.PREPARE: "prepare_poll",
        }.get(self.state, "prepare_poll")
        lo, hi = poll_range(self.cfg, key, (0.8, 1.4))
        return random.uniform(lo, hi)

    # ================================================== 事件
    def _emit(self, kind: str, **payload) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event({"kind": kind, **payload})
        except Exception:  # 界面回调出错不能影响爬塔
            pass

    def _emit_status(self) -> None:
        if self.on_event is None:
            return
        self._refresh_scores()
        self._emit("status", **self.status())

    def _refresh_scores(self) -> None:
        """给界面看的全模板分数，1 秒最多算一次（战斗中别加重负担）。"""
        now = time.time()
        if now - self._last_score_at < 0.9:
            return
        self._last_score_at = now
        scores: dict[str, float] = {}
        for name in self.matcher.templates:
            m = self.matcher.match(name)
            if m is not None:
                scores[name] = m.score
        self.last_scores = scores

    # ================================================== 识别
    # 同分时的优先级：结算 > 战斗 > 准备。
    # 战斗界面底部常驻「自动/倍速」图标，结算时可能还没消失，所以平手时信结算。
    _STATE_TEMPLATES = (
        ("result_win", State.RESULT),
        ("in_battle", State.BATTLE),
        ("btn_challenge", State.PREPARE),
    )

    def _detect(self) -> tuple[State | None, str]:
        """所有达标模板里取分数最高的一个。

        为什么不是「按固定优先级取第一个」：灰度下不同颜色、相同结构的图标（比如红块和紫块
        都是「深底+白块+黑块」）会互相误匹配到 0.9 左右，固定优先级会稳定选错。
        用分数比较能让真正命中的那个（通常 1.00）胜出，平手时再按优先级兜底。
        """
        hits: list[tuple[float, int, State, str]] = []
        best_any: tuple[str, float] | None = None

        for priority, (name, state) in enumerate(self._STATE_TEMPLATES):
            if not self.matcher.has(name):
                continue
            m = self.matcher.match(name)
            if m is None:
                continue
            if best_any is None or m.score > best_any[1]:
                best_any = (name, m.score)
            if m.score >= self.matcher.threshold(name):
                hits.append((m.score, -priority, state, name))

        if not hits:
            return None, self._fallback_detail(best_any)

        if len(hits) > 1:
            self.log.debug("多个模板同时达标：%s",
                           ", ".join(f"{n}={s:.2f}" for s, _, _, n in hits))
        score, _, state, name = max(hits, key=lambda item: (item[0], item[1]))
        return state, f"{name} {score:.2f}"

    def _fallback_detail(self, best_any: tuple[str, float] | None = None) -> str:
        if best_any is None:
            best_any = None
            for name in ("result_win", "in_battle", "btn_challenge"):
                if not self.matcher.has(name):
                    continue
                m = self.matcher.match(name)
                if m is None:
                    continue
                if best_any is None or m.score > best_any[1]:
                    best_any = (name, m.score)
        if best_any is None:
            return "无可用模板"
        name, score = best_any
        return f"未达标（最佳 {name} {score:.2f} / 阈值 {self.matcher.threshold(name):.2f}）"

    def _handle_unknown(self, now: float) -> None:
        if self.unknown_since is None:
            self.unknown_since = now
            self._unknown_saved = False
            self._unknown_warned = False
        waited = now - self.unknown_since

        # 进战斗/进结算的过场动画每次都会短暂落在未知界面：
        # 正常 1~2 秒切屏保持静默（界面左侧「运行状态」仍由 status 事件实时显示），
        # 连续超过 unknown_log_after 秒才记一条 WARNING，避免每次切屏都刷警告。
        if not self._unknown_warned and waited >= self.unknown_log_after:
            self._unknown_warned = True
            self.log.warning("识别不到已知界面已持续 %.1f 秒：%s", waited, self._last_detail)

        # 同理：未知状态连续超过 N 秒才落盘现场图，过场动画不写盘
        if not self._unknown_saved and waited >= self.unknown_save_after:
            self._unknown_saved = True
            path = self.window.save_scene("unknown")
            self.log.warning("未知界面已持续 %.1f 秒，已保存现场：%s", waited, path or "(保存失败)")

        self.log.debug(
            "%s | %s | 完成 %d/%s | 未知持续 %s",
            State.UNKNOWN.value, self._last_detail,
            self.runs_done, self._max_runs_str(), _mmss(waited),
        )
        if waited >= self.unknown_timeout:
            self._pause(
                f"连续 {int(waited)} 秒识别不到任何已知界面",
                "很可能是非预期弹窗（如验证码、公告、网络异常提示）或界面改版。\n"
                "脚本已停在原地，没有尝试乱点，请人工处理后重启脚本。",
                EndCode.UNKNOWN,
            )

    def _switch(self, detected: State, now: float) -> None:
        prev = self.state
        # 局数统计：从战斗/结算回到准备界面，且本局是点过「挑战」开始的。
        # 不再强制要求“必须看到过战斗”：战斗若短于轮询间隔会被整段跳过，
        # 那时从「结算」回到「准备」同样是这局打完的可靠证据（否则会无限重复计数不到）。
        if (detected is State.PREPARE and prev in (State.BATTLE, State.RESULT)
                and self.run_active):
            self._finish_run()
            if self.state is State.DONE:
                return
        self.log.info("状态 %s → %s（%s）", prev.value, detected.value, self._last_detail)
        self.state = detected
        self.last_change = now
        self.dead_clicks = 0
        if self.state is State.BATTLE and self.run_active:
            self.saw_battle = True

    # ================================================== 动作
    def _act(self, detected: State, now: float) -> None:
        if detected is State.PREPARE:
            self._act_prepare(now)
        elif detected is State.RESULT:
            self._act_result(now)
        # 战斗中什么都不做，只保持低频轮询
        # 状态流水只写 DEBUG：界面「运行状态」面板已由 status 事件实时刷新（状态/识别分数/计时），
        # 不需要每秒把同一句话再刷进日志文件和日志框。只有切换状态、点挑战、完成一局等节点才写 INFO。
        self._log_status(detected)

    def _act_prepare(self, now: float) -> None:
        if now - self.last_challenge_click < self.challenge_cooldown:
            return
        m = self.matcher.hit("btn_challenge")
        if m is None:
            return
        self.last_challenge_click = now
        px, py = m.point(margin=0.2)
        changed = self.window.click_client_verify(px, py, "挑战按钮")
        if changed:
            self.run_active = True
            self.saw_battle = False
            self.run_start = time.time()
            self.dead_clicks = 0
            self.last_change = now
            self.log.info("已点击挑战（%d, %d），开始第 %d 局计时", px, py, self.runs_done + 1)
        else:
            self._count_dead_click("挑战按钮点击后画面无变化")

    def _act_result(self, now: float) -> None:
        zone = self.cfg.get("safe_click_zone") or {}
        before = self.window.capture()
        px, py = self.window.click_zone(zone, "结算安全区")
        settle = int((self.cfg.get("click") or {}).get("settle_ms", 400)) / 1000.0
        time.sleep(settle)
        after = self.window.capture()
        if diff_ratio(before, after) >= 0.0015:
            self.last_change = now
            self.dead_clicks = 0
            self.log.debug("结算界面点击 %d,%d 有效", px, py)
        else:
            self._count_dead_click("结算界面点击后画面无变化")

    def _count_dead_click(self, reason: str) -> None:
        self.dead_clicks += 1
        self.log.warning("%s（连续无效 %d/%d）", reason, self.dead_clicks, self.max_dead_clicks)
        if self.dead_clicks >= self.max_dead_clicks:
            self._pause(
                f"连续 {self.dead_clicks} 次点击无效",
                "常见原因：\n"
                "  • 游戏以管理员运行而脚本不是（UIPI 拦截）→ 用管理员终端/管理员方式重跑\n"
                "  • 点击区域是死区 → 调整 safe_click_zone / 重新截素材\n"
                "  • 游戏窗口未真正获得焦点（有置顶窗口遮挡）",
                EndCode.DEAD_CLICKS,
            )

    # ================================================== 兜底
    def _handle_interrupts(self, now: float) -> bool:
        """处理优先级高于状态机的界面。返回 True 表示本 tick 已处理，跳过状态识别。"""
        # 悬赏封印邀请：点拒绝/关闭
        if self.matcher.has("popup_bounty_invite"):
            m = self.matcher.hit("popup_bounty_invite")
            if m is not None:
                point = self.flow.get("bounty_reject_point")
                if isinstance(point, (list, tuple)) and len(point) == 2:
                    px, py = int(point[0]), int(point[1])
                else:
                    # 默认点匹配框左侧 30% 处的中心（一般是“拒绝/关闭”）
                    px = m.x + int(m.w * 0.30)
                    py = m.y + m.h // 2
                self.window.click_client_verify(px, py, "悬赏封印-拒绝")
                self.log.info("已处理悬赏封印邀请（点 %d, %d）", px, py)
                self.last_change = now
                return True

        # 门票不足 → 直接停止
        if self.matcher.has("popup_ticket_empty") and self.matcher.hit("popup_ticket_empty"):
            self._on_ticket_empty()
            return True

        # 体力不足
        if self.matcher.has("popup_stamina_empty") and self.matcher.hit("popup_stamina_empty"):
            self._finish(EndCode.STAMINA_EMPTY, "体力已用尽（识别到体力不足提示）")
            return True

        # Buff 三选一
        if self.buff_action != "disabled" and self.matcher.has("popup_buff_choice"):
            m = self.matcher.hit("popup_buff_choice")
            if m is not None:
                if self.buff_action == "pick_first":
                    px = m.x + int(m.w * 0.15)
                else:
                    px = m.x + m.w // 2
                py = m.y + m.h // 2
                self.window.click_client_verify(px, py, "Buff 选择")
                self.log.info("已处理 Buff 三选一（%s → %d, %d）", self.buff_action, px, py)
                self.last_change = now
                return True

        # 宝箱 / 开箱
        if self.chest_action != "disabled" and self.matcher.has("popup_chest"):
            m = self.matcher.hit("popup_chest")
            if m is not None:
                px, py = m.point(margin=0.3)
                self.window.click_client_verify(px, py, "宝箱")
                self.log.info("已处理宝箱界面（点 %d, %d）", px, py)
                self.last_change = now
                return True

        return False

    def _on_ticket_empty(self) -> None:
        """门票不足一律直接收工（「门票用尽切体力」模式已下线）。

        旧 config.yaml / profile.yaml 里残留的 mode / on_ticket_empty / ticket_switch_point
        在加载阶段就被丢弃了，这里不再读取，也不会因此报错。
        """
        self._finish(EndCode.TICKET_EMPTY, "门票已用尽（识别到门票不足提示）")

    # ================================================== 收尾
    def _finish_run(self) -> None:
        duration = time.time() - self.run_start
        self.runs_done += 1
        self.durations.append(duration)
        self.run_active = False
        self.saw_battle = False
        avg = sum(self.durations) / len(self.durations)
        self.log.info(
            ">>> 第 %d 局完成 | 本局 %s | 平均 %s | 累计 %s",
            self.runs_done, _mmss(duration), _mmss(avg), _mmss(sum(self.durations)),
        )
        if self.max_runs and self.runs_done >= self.max_runs:
            self._finish(EndCode.COMPLETED_RUNS, f"已完成目标 {self.max_runs} 局")
        elif self.time_limit_hit:
            self._finish(EndCode.COMPLETED_DURATION, f"已达到时长上限 {self.max_minutes:g} 分钟")

    def _set_result(self, code: EndCode, reason: str) -> None:
        elapsed = (time.time() - self.started_at) if self.started_at else 0.0
        self.result = {
            "code": code.value,
            "normal": code in NORMAL_ENDINGS,
            "runs": self.runs_done,
            "elapsed": elapsed,
            "message": reason,
        }

    def _finish(self, code: EndCode, reason: str) -> None:
        if self.state is State.DONE and self.result is not None:
            return
        self.state = State.DONE
        self.log.info("=" * 60)
        self.log.info("停止：%s", reason)
        self.log.info("统计：完成 %d 局，累计用时 %s", self.runs_done, _mmss(sum(self.durations)))
        if self.durations:
            self.log.info("单局：最快 %s / 最慢 %s / 平均 %s",
                          _mmss(min(self.durations)), _mmss(max(self.durations)),
                          _mmss(sum(self.durations) / len(self.durations)))
        self.log.info("=" * 60)
        if bool((self.cfg.get("capture") or {}).get("save_on_stop", True)):
            self.window.save_scene("done")
        self._set_result(code, reason)

        gentle = code in NORMAL_ENDINGS or code is EndCode.USER_STOP
        message = (f"{reason}\n\n完成 {self.runs_done} 局，累计 {_mmss(sum(self.durations))}。")
        if gentle:
            # 手动停止不响：人就在电脑前按下按钮，再响一声只会跟系统提示音重复。
            self.notifier.done("阴阳师爬塔已停止", message, sound=code is not EndCode.USER_STOP)
        else:
            self.notifier.paused(f"阴阳师爬塔异常停止：{reason}", message)

    def _pause(self, reason: str, detail: str, code: EndCode = EndCode.ERROR) -> None:
        if self.state is State.PAUSED and self.result is not None:
            return
        self.state = State.PAUSED
        self.log.error("=" * 60)
        self.log.error("已暂停，等待人工接管：%s", reason)
        self.log.error("%s", detail.replace("\n", " "))
        self.log.error("=" * 60)
        self.window.save_scene("paused")
        self._set_result(code, reason)
        self.notifier.paused(f"阴阳师爬塔已暂停：{reason}", f"{detail}\n\n脚本已停下，未做任何绕过尝试。")

    def _user_stop(self) -> None:
        if self.state in (State.DONE, State.PAUSED):
            return
        self._finish(EndCode.USER_STOP, "已手动停止")

    # ================================================== 输出
    def _max_runs_str(self) -> str:
        return str(self.max_runs) if self.max_runs else "∞"

    def _log_status(self, detected: State) -> None:
        """轮询流水（DEBUG 级）：只在 --debug 或日志文件的 DEBUG 记录里出现，不刷控制台与界面日志框。"""
        run_str = _mmss(time.time() - self.run_start) if self.run_active else "—"
        extra = ""
        if self.max_minutes:
            left = self.max_minutes * 60 - (time.time() - self.started_at)
            extra = f" | 剩余额度 {_mmss(left)}"
        self.log.debug(
            "%s | %s | 完成 %d/%s | 本局 %s%s",
            detected.value, self._last_detail, self.runs_done, self._max_runs_str(), run_str, extra,
        )

    def _banner(self) -> None:
        width, height = self.window.size
        info = getattr(self.window, "info", None)
        title = getattr(info, "title", "") or "(未知窗口)"
        self.log.info("=" * 60)
        self.log.info("阴阳师爬塔 · 启动 | 窗口：%s | 客户区 %dx%d", title, width, height)
        self.log.info("目标：%s 局 / %s（门票用尽即停）",
                      self._max_runs_str(),
                      f"{self.max_minutes:g} 分钟" if self.max_minutes else "不限时长")
        self.log.info("轮询：战斗 %s | 结算 %s | 准备 %s",
                      poll_range(self.cfg, "battle_poll", (1.0, 2.0)),
                      poll_range(self.cfg, "result_poll", (0.6, 1.0)),
                      poll_range(self.cfg, "prepare_poll", (0.8, 1.4)))
        self.log.info("熔断：状态无变化 %ss | 未知界面 %ss | 连续空点 %d 次",
                      int(self.stall_timeout), int(self.unknown_timeout), self.max_dead_clicks)
        self.log.info("=" * 60)

    # ================================================== dry-run
    def _run_dry(self) -> int:
        self.log.info("dry-run：只识别、不点击（Ctrl+C 退出）")
        try:
            while not self._stop.is_set():
                frame = self.window.capture()
                self.matcher.set_frame(frame)
                self._dry_tick()
                if self._stop.wait(1.0):
                    break
        except KeyboardInterrupt:
            self.log.info("已手动结束 dry-run")
            return 0
        except WindowLostError as exc:
            self.log.error("窗口失联：%s", exc)
            return 1
        return 0

    def _dry_tick(self) -> None:
        detected, detail = self._detect()
        parts = []
        for name in sorted(self.matcher.templates):
            m = self.matcher.match(name)
            if m is None:
                continue
            flag = "*" if m.score >= self.matcher.threshold(name) else " "
            parts.append(f"{name}={m.score:.3f}{flag}")

        guess = detected or State.UNKNOWN
        action = {
            State.PREPARE: "将点击挑战按钮",
            State.RESULT: "将点击结算安全区",
            State.BATTLE: "将等待（低频轮询）",
            State.UNKNOWN: "不做任何操作",
        }[guess]
        self.log.info("[DRY] 推断 %-6s | %s | %s",
                      guess.value, action, "  ".join(parts) or "无可用模板")
