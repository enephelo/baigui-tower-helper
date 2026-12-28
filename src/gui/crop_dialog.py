# -*- coding: utf-8 -*-
"""「抓图 + 框选裁剪」对话框。

为什么要自己抓图：外部截图工具常常带缩放（125% DPI、微信截图缩放等），
模板和游戏客户区一旦差几个像素，TM_CCOEFF_NORMED 分数就会掉下来。
这里直接拿 mss 截到的客户区原图，框选多少像素就存多少像素。
"""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

import numpy as np

from .imagery import bgr_to_photo

_MIN_SIDE = 6


class CropDialog(tk.Toplevel):
    def __init__(self, master, frame: np.ndarray, template_label: str,
                 on_save: Callable[[np.ndarray], None],
                 recapture: Callable[[], np.ndarray | None] | None = None):
        super().__init__(master)
        self.title(f"框选素材 · {template_label}")
        self.transient(master)
        self.resizable(False, False)
        self.frame_bgr = frame
        self.on_save = on_save
        self.recapture = recapture

        self._scale = 1.0
        self._photo = None
        self._rect_id = None
        self._anchor: tuple[int, int] | None = None
        self._sel: tuple[int, int, int, int] | None = None  # 原图坐标
        self._disp_size = (0, 0)

        self._build()
        self._render(frame)
        self.grab_set()
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Return>", lambda _e: self._save())
        self.update_idletasks()
        self._center(master)

    # -- 布局 --------------------------------------------------------
    def _build(self) -> None:
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)

        ttk.Label(
            outer,
            text="按住左键拖拽，框住按钮/图标的「本体」（避开背景动画、光效、滚动条）。框多大就存多大，不会被缩放。",
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w", pady=(0, 6))

        self.canvas = tk.Canvas(outer, highlightthickness=0, bd=1, relief="solid",
                                cursor="crosshair", background="#101010")
        self.canvas.pack()
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

        info = ttk.Frame(outer)
        info.pack(fill="x", pady=(8, 4))
        self.lbl_info = ttk.Label(info, text="尚未框选", font=("Microsoft YaHei UI", 9))
        self.lbl_info.pack(side="left")
        ttk.Label(info, text="双击可重选", font=("Microsoft YaHei UI", 8),
                  foreground="#8a8a8a").pack(side="left", padx=10)

        btns = ttk.Frame(outer)
        btns.pack(fill="x", pady=(6, 0))
        self.btn_save = ttk.Button(btns, text="保存为模板", command=self._save, state="disabled")
        self.btn_save.pack(side="right")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right", padx=6)
        if self.recapture is not None:
            ttk.Button(btns, text="重新截一张", command=self._recapture).pack(side="left")

    def _center(self, master) -> None:
        try:
            x = master.winfo_rootx() + max(0, (master.winfo_width() - self.winfo_width()) // 2)
            y = master.winfo_rooty() + max(0, (master.winfo_height() - self.winfo_height()) // 2)
            self.geometry(f"+{x}+{y}")
        except Exception:
            pass

    # -- 渲染 --------------------------------------------------------
    def _render(self, frame: np.ndarray) -> None:
        self.frame_bgr = frame
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        max_w = int(screen_w * 0.88)
        max_h = int(screen_h * 0.72)
        self._photo, self._scale = bgr_to_photo(frame, max_w, max_h)
        self._disp_size = (self._photo.width(), self._photo.height())
        self.canvas.configure(width=self._disp_size[0], height=self._disp_size[1])
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self._photo)
        self._rect_id = None
        self._sel = None
        self._anchor = None
        self.btn_save.configure(state="disabled")
        h, w = frame.shape[:2]
        self.lbl_info.configure(text=f"原图 {w}×{h} px（显示缩放 {self._scale * 100:.0f}%）· 尚未框选")

    # -- 交互 --------------------------------------------------------
    def _clamp(self, x: int, y: int) -> tuple[int, int]:
        w, h = self._disp_size
        return max(0, min(int(x), w - 1)), max(0, min(int(y), h - 1))

    def _on_press(self, event) -> None:
        self._anchor = self._clamp(event.x, event.y)
        if self._rect_id is not None:
            self.canvas.delete(self._rect_id)
        x, y = self._anchor
        self._rect_id = self.canvas.create_rectangle(x, y, x, y, outline="#ff4d4f", width=2, dash=(4, 2))

    def _on_drag(self, event) -> None:
        if self._anchor is None or self._rect_id is None:
            return
        x, y = self._clamp(event.x, event.y)
        ax, ay = self._anchor
        self.canvas.coords(self._rect_id, ax, ay, x, y)
        self._update_sel(x, y)

    def _on_release(self, event) -> None:
        if self._anchor is None:
            return
        x, y = self._clamp(event.x, event.y)
        self._update_sel(x, y)
        if self._sel is None:
            return
        w, h = self._sel[2] - self._sel[0], self._sel[3] - self._sel[1]
        if w < _MIN_SIDE or h < _MIN_SIDE:
            self.btn_save.configure(state="disabled")
            self.lbl_info.configure(text=f"选区太小（{w}×{h} px），至少 {_MIN_SIDE}×{_MIN_SIDE}")

    def _update_sel(self, x: int, y: int) -> None:
        ax, ay = self._anchor
        x0, x1 = sorted((ax, x))
        y0, y1 = sorted((ay, y))
        ox0, oy0 = int(round(x0 / self._scale)), int(round(y0 / self._scale))
        ox1, oy1 = int(round(x1 / self._scale)), int(round(y1 / self._scale))
        h, w = self.frame_bgr.shape[:2]
        ox0, oy0 = max(0, min(ox0, w)), max(0, min(oy0, h))
        ox1, oy1 = max(0, min(ox1, w)), max(0, min(oy1, h))
        self._sel = (ox0, oy0, ox1, oy1)
        sw, sh = ox1 - ox0, oy1 - oy0
        state = "normal" if sw >= _MIN_SIDE and sh >= _MIN_SIDE else "disabled"
        self.btn_save.configure(state=state)
        self.lbl_info.configure(text=f"选区 {sw}×{sh} px  @ 客户区 ({ox0}, {oy0})")

    # -- 动作 --------------------------------------------------------
    def _recapture(self) -> None:
        if self.recapture is None:
            return
        frame = self.recapture()
        if frame is None:
            return
        self._render(frame)

    def _save(self) -> None:
        if self._sel is None:
            return
        x0, y0, x1, y1 = self._sel
        if x1 - x0 < _MIN_SIDE or y1 - y0 < _MIN_SIDE:
            messagebox.showwarning("选区太小", f"至少框选 {_MIN_SIDE}×{_MIN_SIDE} 像素。", parent=self)
            return
        crop = self.frame_bgr[y0:y1, x0:x1].copy()
        try:
            self.on_save(crop)
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
            return
        self.destroy()
