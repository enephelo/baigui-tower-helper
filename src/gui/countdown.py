# -*- coding: utf-8 -*-
"""关机倒计时窗（置顶，可一键取消）。

系统层面的 `shutdown /s /t N` 已在跑，这个窗只是把人能看见的「后悔按钮」放在最前面。
关掉窗口 = 取消关机，避免用户找不到取消入口。
"""

from __future__ import annotations

import time
import tkinter as tk
from tkinter import ttk
from typing import Callable


class ShutdownCountdown(tk.Toplevel):
    def __init__(self, master, seconds: int, on_cancel: Callable[[], None],
                 title: str = "即将自动关机"):
        super().__init__(master)
        self.title(title)
        self.on_cancel = on_cancel
        self.deadline = time.time() + int(seconds)
        self.total = max(1, int(seconds))
        self._done = False

        self.resizable(False, False)
        self.attributes("-topmost", True)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.protocol("WM_DELETE_WINDOW", self._cancel)

        outer = ttk.Frame(self, padding=18)
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text="爬塔已正常结束，系统即将自动关机",
                  font=("Microsoft YaHei UI", 11)).pack(anchor="w")
        self.lbl_time = ttk.Label(outer, text=f"{int(seconds)} 秒后关机",
                                  font=("Microsoft YaHei UI", 30, "bold"), foreground="#c0392b")
        self.lbl_time.pack(anchor="w", pady=(6, 4))
        self.bar = ttk.Progressbar(outer, mode="determinate", maximum=100, length=320)
        self.bar.pack(fill="x", pady=(0, 8))
        ttk.Label(outer, text="点下面的按钮立即取消（等同 shutdown /a）。关闭本窗口也会取消。",
                  font=("Microsoft YaHei UI", 8), foreground="#666").pack(anchor="w")

        btns = ttk.Frame(outer)
        btns.pack(fill="x", pady=(10, 0))
        self.btn_cancel = ttk.Button(btns, text="取消关机", command=self._cancel)
        self.btn_cancel.pack(side="right")

        self.update_idletasks()
        self._center(master)
        self._tick()

    def _center(self, master) -> None:
        try:
            x = master.winfo_rootx() + max(0, (master.winfo_width() - self.winfo_width()) // 2)
            y = master.winfo_rooty() + max(0, (master.winfo_height() - self.winfo_height()) // 2)
            self.geometry(f"+{x}+{y}")
        except Exception:
            self.geometry("+120+120")

    def _tick(self) -> None:
        if self._done:
            return
        left = self.deadline - time.time()
        if left <= 0:
            self.lbl_time.configure(text="正在关机…")
            self.bar.configure(value=100)
            self.btn_cancel.configure(state="disabled")
            return
        self.lbl_time.configure(text=f"{int(left) + 1} 秒后关机")
        self.bar.configure(value=max(0.0, 100.0 * (1 - left / self.total)))
        self.after(200, self._tick)

    def _cancel(self) -> None:
        if self._done:
            return
        self._done = True
        self.btn_cancel.configure(state="disabled")
        try:
            self.on_cancel()
        finally:
            self.destroy()
