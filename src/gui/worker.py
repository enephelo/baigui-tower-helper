# -*- coding: utf-8 -*-
"""后台线程跑状态机：主线程只读队列，绝不在工作线程里碰 Tk。"""

from __future__ import annotations

import logging
import queue
import threading
import time
import traceback
from pathlib import Path

from ..matcher import TemplateMatcher
from ..notify import Notifier
from ..state_machine import TowerBot
from ..winio import GameWindow, WindowLostError


class QueueLogHandler(logging.Handler):
    """把日志记录塞进队列，由界面线程渲染。"""

    def __init__(self, target: queue.Queue, level: int = logging.INFO):
        super().__init__(level)
        self.queue = target

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put({"kind": "log", "level": record.levelname, "text": record.getMessage()})
        except Exception:  # 界面关掉后再写日志不能炸线程
            pass


class BotRunner:
    def __init__(self, target_queue: queue.Queue, logger):
        self.queue = target_queue
        self.log = logger
        self.thread: threading.Thread | None = None
        self.bot: TowerBot | None = None
        self._stop = threading.Event()
        self.started_at = 0.0

    @property
    def running(self) -> bool:
        return self.thread is not None and self.thread.is_alive()

    # -- 控制 --------------------------------------------------------
    def start(self, cfg: dict, max_runs: int, max_minutes: int) -> bool:
        if self.running:
            return False
        self._stop.clear()
        self.bot = None
        self.started_at = time.time()
        self.thread = threading.Thread(
            target=self._target, args=(cfg, max_runs, max_minutes),
            name="tower-bot", daemon=True,
        )
        self.thread.start()
        return True

    def stop(self) -> None:
        """请求停止：只置标志，让状态机在自己的检查点退出。"""
        self._stop.set()
        bot = self.bot
        if bot is not None:
            bot.request_stop()

    # -- 线程体 ------------------------------------------------------
    def _emit(self, event: dict) -> None:
        try:
            self.queue.put(event)
        except Exception:
            pass

    def _end(self, code: str, normal: bool, message: str, runs: int = 0,
             elapsed: float = 0.0, belled: bool = False) -> None:
        self._emit({"kind": "end", "code": code, "normal": normal, "message": message,
                    "runs": runs, "elapsed": elapsed, "belled": bool(belled)})

    def _target(self, cfg: dict, max_runs: int, max_minutes: int) -> None:
        window = None
        try:
            window = GameWindow(cfg, self.log)
            info = window.attach()
            self._emit({"kind": "attached", "title": info.title,
                        "size": (info.box[2], info.box[3])})

            assets_dir = Path((cfg.get("paths") or {}).get("assets", "assets"))
            matcher = TemplateMatcher(cfg.get("match") or {}, assets_dir, self.log)
            missing_required, missing_optional = matcher.load()
            if missing_required:
                names = "、".join(f"{name}({fn})" for name, fn in missing_required)
                self._end("config", False, f"缺少必需素材：{names}")
                return
            if missing_optional:
                self.log.warning("可选素材缺失，对应分支跳过：%s",
                                 "、".join(name for name, _ in missing_optional))

            # 提示音由界面「结束后播放提示音」控制（写进 cfg["notify"]["bell"]）；
            # 关掉时连状态机里的异常响铃也一起静音，只留界面提示。
            notify_cfg = cfg.get("notify") or {}
            notifier = Notifier(
                {"bell": bool(notify_cfg.get("bell", True)), "message_box": False}, self.log
            )
            bot = TowerBot(cfg, window, matcher, notifier, self.log, on_event=self._emit)
            self.bot = bot
            if self._stop.is_set():
                bot.request_stop()

            bot.run(max_runs=max_runs, max_minutes=max_minutes)
            result = bot.result or {
                "code": "error", "normal": False,
                "message": "状态机结束但未记录原因", "runs": bot.runs_done,
                "elapsed": time.time() - self.started_at,
            }
            self._end(result["code"], bool(result["normal"]), result["message"],
                      int(result["runs"]), float(result["elapsed"]),
                      belled=notifier.rang > 0)
        except WindowLostError as exc:
            self.log.error("窗口失联：%s", exc)
            self._end("window_lost", False, f"窗口失联：{exc}")
        except Exception as exc:  # 兜底：任何未捕获异常都要让界面知道
            self.log.error("运行异常：%s", exc)
            self.log.debug("%s", traceback.format_exc())
            self._end("error", False, f"运行异常：{exc}")
        finally:
            self.bot = None
            if window is not None:
                try:
                    window.close()
                except Exception:
                    pass
            self.log.info("后台线程结束")
