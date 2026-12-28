# -*- coding: utf-8 -*-
"""核心回归测试（标准库 unittest，不需要 pytest）。

运行：
    python tests/test_core.py
    python -m unittest discover -s tests -p "test_*.py"

覆盖：
  1. 状态机跑完 1 局：关键节点日志齐全、轮询流水只进 DEBUG、过场未知不刷警告
  2. 连续未知界面：超过 unknown_log_after 才警告一次；超时暂停并保存现场
  3. 门票不足：一律直接停止；旧配置里的切体力字段被忽略
  4. 旧 config.yaml / profile.yaml 残留 mode 等字段：加载不报错、保存不再写回
  5. 日志清理：只留最近 N 份 tower_*.log / selftest_*.log；按天合并追加写
  6. 界面：左侧「运行目标」里不再有「模式」控件
"""

from __future__ import annotations

import copy
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import (DEFAULTS, LEGACY_FLOW_KEYS, ensure_config, load_config)  # noqa: E402
from src.logger import prune_old_logs, setup_logging  # noqa: E402
from src.matcher import Match  # noqa: E402
from src.notify import Notifier  # noqa: E402
from src.persist import DEFAULT_GUI_STATE  # noqa: E402
from src.profiles import ProfileStore  # noqa: E402
from src.state_machine import EndCode, State, TowerBot  # noqa: E402


# --------------------------------------------------------------------- 测试替身
class ListHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records: list[tuple[str, str]] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append((record.levelname, record.getMessage()))


def make_logger():
    logger = logging.getLogger("tower-test")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    logger.handlers.clear()
    handler = ListHandler()
    logger.addHandler(handler)
    return logger, handler


class FakeMatcher:
    NAMES = ("btn_challenge", "in_battle", "result_win",
             "popup_ticket_empty", "popup_stamina_empty")

    def __init__(self):
        self.templates = {name: object() for name in self.NAMES}
        self.thresholds = {"btn_challenge": 0.85, "in_battle": 0.80, "result_win": 0.82,
                           "popup_ticket_empty": 0.80, "popup_stamina_empty": 0.80}
        self.scores = {name: 0.0 for name in self.NAMES}
        self.frame = None

    def set(self, **scores):
        for name in self.NAMES:
            self.scores[name] = 0.0
        self.scores.update(scores)

    def set_frame(self, frame):
        self.frame = frame

    def has(self, name):
        return name in self.templates

    def threshold(self, name):
        return self.thresholds.get(name, 0.82)

    def match(self, name):
        if name not in self.templates:
            return None
        return Match(name, float(self.scores.get(name, 0.0)), 100, 100, 60, 40)

    def hit(self, name):
        m = self.match(name)
        if m is None or m.score < self.threshold(name):
            return None
        return m


class FakeWindow:
    def __init__(self):
        self.info = SimpleNamespace(title="合成测试窗口")
        self.size = (1167, 657)
        self.bytes_size = (1167, 657)
        self.clicks: list[tuple[int, int, str]] = []
        self.scenes: list[str] = []
        self._toggle = 0

    def capture(self):
        # 每帧黑白交替：click 后的 before/after 帧差一定 > 阈值，避免误判“空点”
        self._toggle ^= 1
        return np.full((8, 8, 3), 255 if self._toggle else 0, dtype=np.uint8)

    def click_client_verify(self, x, y, tag=""):
        self.clicks.append((int(x), int(y), tag))
        return True

    def click_zone(self, zone, tag=""):
        self.clicks.append((10, 10, tag))
        return 10, 10

    def save_scene(self, tag):
        self.scenes.append(tag)
        return Path(f"{tag}.png")

    def close(self):
        pass


def make_cfg(**flow_overrides):
    cfg = copy.deepcopy(DEFAULTS)
    cfg["click"]["settle_ms"] = 0
    cfg["flow"].update({"battle_poll": [0.01, 0.01], "result_poll": [0.01, 0.01],
                        "prepare_poll": [0.01, 0.01], "challenge_cooldown": 0.0})
    cfg["flow"].update(flow_overrides)
    return cfg


def make_bot(cfg):
    logger, handler = make_logger()
    window, matcher = FakeWindow(), FakeMatcher()
    notifier = Notifier({"bell": False, "message_box": False}, logger)
    bot = TowerBot(cfg, window, matcher, notifier, logger)
    bot.state = State.UNKNOWN    # 与 run() 进入主循环时一致
    bot.started_at = 0.0
    bot.last_change = 0.0
    return bot, window, matcher, handler


def non_debug(handler):
    return [(lvl, msg) for lvl, msg in handler.records if lvl != "DEBUG"]


# --------------------------------------------------------------------- 状态机
class StateMachineLogTest(unittest.TestCase):
    def test_single_run_logs_are_concise_and_complete(self):
        cfg = make_cfg(max_runs=1)
        bot, win, matcher, handler = make_bot(cfg)

        # 准备界面 → 点挑战
        matcher.set(btn_challenge=0.95)
        bot._tick_once(0.0)
        self.assertIs(bot.state, State.PREPARE)
        self.assertTrue(bot.run_active)

        # 过场动画：0.5s 识别不到 —— 不应有任何警告
        matcher.set()
        bot._tick_once(0.5)
        self.assertIs(bot.state, State.PREPARE)

        # 进入战斗，并连续轮询 4 次（模拟 4.8 秒）
        matcher.set(in_battle=0.93)
        bot._tick_once(1.0)
        self.assertIs(bot.state, State.BATTLE)
        before = len(non_debug(handler))
        for k in range(4):
            matcher.set(in_battle=0.93)
            bot._tick_once(1.4 + k * 1.2)
        self.assertEqual(len(non_debug(handler)), before, "战斗中轮询不应产生 INFO 及以上日志")

        # 结算 → 点安全区 → 回准备 → 完成第 1 局并结束
        matcher.set(result_win=0.95)
        bot._tick_once(6.2)
        self.assertIs(bot.state, State.RESULT)
        matcher.set(btn_challenge=0.95)
        bot._tick_once(7.5)
        self.assertIs(bot.state, State.DONE)
        self.assertEqual(bot.runs_done, 1)
        self.assertEqual(bot.result["code"], EndCode.COMPLETED_RUNS.value)
        self.assertTrue(bot.result["normal"])

        records = non_debug(handler)
        text = "\n".join(msg for _, msg in records)
        for needle in ("状态 未知界面 → 准备界面", "状态 准备界面 → 战斗中", "状态 战斗中 → 结算界面",
                       "已点击挑战", ">>> 第 1 局完成", "停止：已完成目标 1 局", "统计：完成 1 局"):
            self.assertIn(needle, text)
        # 短暂过场不告警；轮询流水只进 DEBUG
        self.assertNotIn("识别不到已知界面", text)
        self.assertNotIn("未知持续", text)
        self.assertFalse(any("| 完成 0/1 |" in msg for _, msg in records))
        self.assertTrue(any(lvl == "DEBUG" and "完成 0/1" in msg for lvl, msg in handler.records))
        # 一局下来的 INFO+ 行数受控（启动横幅 + 状态切换 + 点击 + 收尾）
        self.assertLessEqual(len(records), 20, msg=text)

    def test_transient_unknown_is_silent_until_threshold(self):
        cfg = make_cfg(unknown_log_after=3.0, unknown_pause_after=30.0, unknown_save_after=5.0)
        bot, _win, matcher, handler = make_bot(cfg)

        matcher.set()
        for t in (0.0, 1.0, 2.0):
            bot._tick_once(t)
        warnings = [msg for lvl, msg in handler.records if lvl == "WARNING"]
        self.assertEqual(warnings, [], "未知不足 3 秒不应告警")

        bot._tick_once(3.2)
        warnings = [msg for lvl, msg in handler.records if lvl == "WARNING"]
        self.assertEqual(len(warnings), 1)
        self.assertIn("识别不到已知界面已持续", warnings[0])

        bot._tick_once(4.4)
        self.assertEqual(len([m for lvl, m in handler.records if lvl == "WARNING"]), 1,
                         "同一次未知只警告一次，不逐秒刷")

        # 回到已知界面后，再出现 0.6 秒的过场未知 —— 仍不告警
        matcher.set(btn_challenge=0.95)
        bot._tick_once(5.0)
        matcher.set()
        bot._tick_once(6.0)
        bot._tick_once(6.6)
        self.assertEqual(len([m for lvl, m in handler.records
                              if lvl == "WARNING" and "识别不到已知界面" in m]), 1)

    def test_sustained_unknown_saves_scene_and_pauses(self):
        cfg = make_cfg(unknown_log_after=3.0, unknown_pause_after=10.0, unknown_save_after=5.0)
        bot, win, matcher, handler = make_bot(cfg)

        matcher.set()
        for t in range(0, 12):
            bot._tick_once(float(t))
            if bot.state is State.PAUSED:
                break
        self.assertIs(bot.state, State.PAUSED)
        self.assertEqual(bot.result["code"], EndCode.UNKNOWN.value)
        self.assertEqual(win.scenes, ["unknown", "paused"])

        warnings = [msg for lvl, msg in handler.records if lvl == "WARNING"]
        self.assertEqual(len(warnings), 2, warnings)   # 3s 警告一条 + 5s 存图一条
        self.assertIn("识别不到已知界面已持续", warnings[0])
        self.assertIn("已保存现场", warnings[1])
        infos = [msg for lvl, msg in handler.records if lvl == "INFO"]
        self.assertFalse(any("未知持续" in msg for msg in infos), "未知界面轮询不应写 INFO 流水")

    def test_ticket_empty_stops_and_ignores_legacy_switch_config(self):
        cfg = make_cfg()
        # 模拟旧配置：mode/on_ticket_empty/ticket_switch_point 还在，状态机应完全忽略
        cfg["flow"].update({"mode": "ticket_then_stamina", "on_ticket_empty": "switch",
                            "ticket_switch_point": [123, 456]})
        bot, win, matcher, _handler = make_bot(cfg)

        matcher.set(popup_ticket_empty=0.95)
        bot._tick_once(0.0)
        self.assertIs(bot.state, State.DONE)
        self.assertEqual(bot.result["code"], EndCode.TICKET_EMPTY.value)
        self.assertTrue(bot.result["normal"])
        self.assertFalse(any(tag == "切换体力" for _, _, tag in win.clicks))
        self.assertEqual(win.clicks, [])


# --------------------------------------------------------------------- 旧配置兼容
class LegacyConfigTest(unittest.TestCase):
    def test_load_config_tolerates_legacy_flow_and_gui_keys(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.yaml"
            path.write_text(
                "flow:\n"
                "  mode: ticket_then_stamina\n"
                "  on_ticket_empty: switch\n"
                "  ticket_switch_point: [10, 20]\n"
                "  max_runs: 3\n"
                "gui:\n"
                "  mode: ticket_then_stamina\n"
                "  max_runs: 2\n",
                encoding="utf-8",
            )
            cfg = load_config(path)
            for key in LEGACY_FLOW_KEYS:
                self.assertNotIn(key, cfg["flow"])
            self.assertEqual(cfg["flow"]["max_runs"], 3)
            self.assertEqual(cfg["paths"]["keep_last_logs"], 20)
            self.assertEqual(cfg["flow"]["unknown_log_after"], 3.0)
            self.assertNotIn("mode", DEFAULT_GUI_STATE)

    def test_ensure_config_template_has_no_mode_fields(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.yaml"
            self.assertTrue(ensure_config(path))
            text = path.read_text(encoding="utf-8")
            flow_part = text.split("flow:", 1)[1].split("safe_click_zone:", 1)[0]
            for key in ("mode:", "on_ticket_empty:", "ticket_switch_point:"):
                self.assertNotIn(key, flow_part)
            self.assertIn("keep_last_logs: 20", text)
            self.assertIn("unknown_log_after:", text)

    def test_profile_load_drops_legacy_keys_and_save_omits_them(self):
        import yaml

        with tempfile.TemporaryDirectory() as td:
            store = ProfileStore(Path(td) / "profiles")
            name = store.ensure_default()
            fresh = store.get(name).yaml_path.read_text(encoding="utf-8")
            for key in ("mode:", "on_ticket_empty:", "ticket_switch_point:"):
                self.assertNotIn(key, fresh)

            # 手工写入旧版本格式的 profile.yaml（带 mode 等字段）
            legacy = {
                "name": name,
                "templates": store.load(name)["templates"],
                "flow": {
                    "mode": "ticket_then_stamina",
                    "on_ticket_empty": "switch",
                    "ticket_switch_point": [11, 22],
                    "stall_timeout": 77,
                },
            }
            store.get(name).yaml_path.write_text(
                yaml.safe_dump(legacy, allow_unicode=True, sort_keys=False), encoding="utf-8")

            data = store.load(name)
            for key in LEGACY_FLOW_KEYS:
                self.assertNotIn(key, data["flow"])
            self.assertEqual(data["flow"]["stall_timeout"], 77)
            self.assertIn("bounty_reject_point", data["flow"])

            # 再保存：旧字段不会被写回去
            store.save(name, data)
            saved = store.get(name).yaml_path.read_text(encoding="utf-8")
            for key in ("mode:", "on_ticket_empty:", "ticket_switch_point:"):
                self.assertNotIn(key, saved)
            self.assertIn("stall_timeout: 77", saved)


# --------------------------------------------------------------------- 日志
class LoggingTest(unittest.TestCase):
    def _touch(self, path: Path, mtime: float) -> None:
        path.write_text("x", encoding="utf-8")
        os.utime(path, (mtime, mtime))

    def test_prune_keeps_newest_n_across_both_patterns(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            base = 1_700_000_000
            for i in range(24):
                self._touch(d / f"tower_202612{i:02d}_120000.log", base + i)
            for i in range(6):
                self._touch(d / f"selftest_202612{i:02d}_120000.log", base + 100 + i)
            self._touch(d / "other.log", base + 200)   # 不在清理范围，必须保留

            removed = prune_old_logs(d, 20)
            self.assertEqual(len(removed), 10)
            left = {p.name for p in d.glob("*.log")}
            self.assertIn("other.log", left)
            self.assertEqual(len(left - {"other.log"}), 20)
            # 最新 6 个 selftest 全保留；tower 保留 i=10..23
            self.assertIn("selftest_20261205_120000.log", left)
            self.assertIn("tower_20261223_120000.log", left)
            self.assertIn("tower_20261210_120000.log", left)
            self.assertNotIn("tower_20261209_120000.log", left)
            self.assertNotIn("tower_20261200_120000.log", left)

    def test_prune_zero_or_negative_disables_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for i in range(25):
                self._touch(d / f"tower_202612{i:02d}_120000.log", 1_700_000_000 + i)
            self.assertEqual(prune_old_logs(d, 0), [])
            self.assertEqual(prune_old_logs(d, -5), [])
            self.assertEqual(len(list(d.glob("tower_*.log"))), 25)

    def test_setup_logging_appends_to_same_day_file_and_prunes(self):
        with tempfile.TemporaryDirectory() as td:
            log_dir = Path(td) / "logs"
            log_dir.mkdir()
            keep = []
            for i in range(22):
                old = log_dir / f"selftest_202601{i:02d}_000000.log"
                self._touch(old, 1_700_000_000 + i)
                keep.append(old)

            logger = setup_logging(log_dir, logging.INFO, keep_last=20)
            logger.info("第一段")
            for h in list(logger.handlers):
                h.flush()
                h.close()
            logger.handlers.clear()

            def count_logs() -> int:
                return len(list(log_dir.glob("tower_*.log")) + list(log_dir.glob("selftest_*.log")))

            # 22 个旧 selftest + 新建的今日 tower 文件 → 立刻清到 20（不会出现 21 份）
            self.assertEqual(count_logs(), 20)

            logger = setup_logging(log_dir, logging.INFO, keep_last=20)
            logger.info("第二段")
            for h in list(logger.handlers):
                h.flush()
                h.close()
            logger.handlers.clear()

            files = sorted(log_dir.glob("tower_*.log"))
            self.assertEqual(len(files), 1, "同一天应共用一个 tower_YYYYMMDD.log")
            self.assertRegex(files[0].name, r"^tower_\d{8}\.log$")
            text = files[0].read_text(encoding="utf-8")
            self.assertIn("第一段", text)
            self.assertIn("第二段", text)
            self.assertIn("新会话", text, "第二次启动应在文件里留下会话分隔")
            self.assertEqual(count_logs(), 20)


# --------------------------------------------------------------------- 界面
class GuiLayoutTest(unittest.TestCase):
    def test_left_panel_has_no_mode_widget(self):
        try:
            import tkinter  # noqa: F401
            from src.gui import app as app_mod
        except Exception as exc:  # pragma: no cover - 无 tkinter 的精简 Python
            self.skipTest(f"tkinter 不可用：{exc}")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ensure_config(root / "config.yaml")
            orig = app_mod.app_root
            app_mod.app_root = lambda: root
            app = None
            try:
                app = app_mod.TowerApp()
                app.withdraw()
                self.assertFalse(hasattr(app, "var_mode"), "var_mode 应已移除")
                self.assertFalse(hasattr(app, "_mode_key"), "_mode_key 应已移除")

                texts: list[str] = []

                def walk(widget):
                    try:
                        value = widget.cget("text")
                        if isinstance(value, str):
                            texts.append(value)
                    except Exception:
                        pass
                    for child in widget.winfo_children():
                        walk(child)

                walk(app)
                joined = "\n".join(texts)
                self.assertNotIn("仅用活动门票", joined)
                self.assertNotIn("门票用尽切体力", joined)
                self.assertNotIn("模式", joined)
                # 其它关键控件还在
                for needle in ("活动方案", "游戏窗口", "运行目标", "局数上限", "时长上限",
                               "开始爬塔  F5", "运行状态"):
                    self.assertIn(needle, joined)
            finally:
                if app is not None:
                    try:
                        app._on_close()
                    except Exception:
                        pass
                app_mod.app_root = orig
                # 界面把日志处理器挂到了全局 "tower" logger 上，测试结束要关掉，
                # 否则 Windows 会锁住临时目录里的日志文件导致清理失败
                tower_logger = logging.getLogger("tower")
                for h in list(tower_logger.handlers):
                    try:
                        h.close()
                    except Exception:
                        pass
                tower_logger.handlers.clear()


if __name__ == "__main__":
    unittest.main(verbosity=2)
