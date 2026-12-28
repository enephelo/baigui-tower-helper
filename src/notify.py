# -*- coding: utf-8 -*-
"""提醒：响铃 + 桌面弹窗。

原则：**只提醒，不代按**。出现验证码、掉线、未知界面时立刻停下来叫人，绝不尝试绕过。
弹窗放在守护线程里，避免 MessageBox 阻塞主流程（否则 Ctrl+C 都按不动）。

音量约定（别加回去，会吵）：
  正常结束 1 声、异常暂停 2 声，都是短促轻响。
  早期版本在 `_beep` 里给每一声再叠一个低音，`done()` 传 2 就变成 4 声、`paused()` 传 3
  就变成 6 声，再叠上界面自己的 Tk 铃声会非常吵——已去掉；`rang` 记录真实发声次数，
  供界面判断“要不要补一声”，从根上避免双重响铃。
"""

from __future__ import annotations

import ctypes
import threading
import time

try:
    import winsound
except ImportError:  # pragma: no cover - 非 Windows
    winsound = None

MB_OK = 0x00000000
MB_ICONWARNING = 0x00000030
MB_ICONINFORMATION = 0x00000040
MB_TOPMOST = 0x00040000
MB_SETFOREGROUND = 0x00010000


class Notifier:
    def __init__(self, cfg: dict, logger):
        cfg = cfg or {}
        self.bell = bool(cfg.get("bell", True))
        self.message_box = bool(cfg.get("message_box", True))
        self.log = logger
        self.rang = 0           # 实际发声次数：界面据此决定是否补响，避免双重响铃
        self._msgbox_open = False

    # -- 声音 --------------------------------------------------------
    def _beep(self, times: int = 1, freq: int = 740, dur: int = 130) -> None:
        """短促轻响：传几次就响几次，不再叠加低音。"""
        if not self.bell:
            return
        times = max(1, int(times))
        self.rang += times
        if winsound is None:  # pragma: no cover
            print("\a", end="", flush=True)
            return
        try:
            for i in range(times):
                winsound.Beep(int(freq * (1.0 if i == 0 else 0.85)), dur)
                if i + 1 < times:
                    time.sleep(0.05)
        except Exception:  # 没声卡 / 被系统策略禁用
            print("\a", end="", flush=True)

    # -- 弹窗 --------------------------------------------------------
    def _show_box(self, title: str, message: str, icon_flag: int) -> None:
        if self._msgbox_open:
            return
        self._msgbox_open = True

        def _run():
            try:
                ctypes.windll.user32.MessageBoxW(
                    None, message, title, MB_OK | icon_flag | MB_TOPMOST | MB_SETFOREGROUND
                )
            except Exception:
                pass
            finally:
                self._msgbox_open = False

        threading.Thread(target=_run, name="msgbox", daemon=True).start()

    # -- 对外 --------------------------------------------------------
    def done(self, title: str, message: str, sound: bool = True) -> None:
        """正常结束（达到次数 / 时长 / 门票体力耗尽）：一声轻响 + 可选弹窗。

        ``sound=False`` 用于手动停止——人就在电脑前，不必再响。
        """
        self.log.info("提醒：%s", title)
        if sound:
            self._beep(1, freq=740, dur=140)
        if self.message_box:
            self._show_box(title, message, MB_ICONINFORMATION)

    def paused(self, title: str, message: str) -> None:
        """异常暂停（超时/未知界面/点击无效）：两声短响 + 弹窗，等人接手。"""
        self.log.error("需要人工接管：%s", title)
        self._beep(2, freq=988, dur=170)
        if self.message_box:
            self._show_box(title, message, MB_ICONWARNING)
