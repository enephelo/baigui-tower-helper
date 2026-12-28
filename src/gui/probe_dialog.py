# -*- coding: utf-8 -*-
"""「测试当前识别」结果窗：一帧截图 + 各模板匹配分数（不点击任何东西）。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

import numpy as np

from ..profiles import TEMPLATE_LABELS
from .imagery import bgr_to_photo, draw_matches


class ProbeDialog(tk.Toplevel):
    def __init__(self, master, frame: np.ndarray, result: dict,
                 client_size: tuple[int, int] | None = None,
                 note: str = "", on_refresh: Callable[[], tuple[np.ndarray, dict] | None] | None = None):
        super().__init__(master)
        self.title("测试当前识别（dry-run，不点击）")
        self.transient(master)
        self.result = result
        self.on_refresh = on_refresh
        self._photo = None

        self._build(client_size, note)
        self._render(frame, result)
        self.grab_set()
        self.bind("<Escape>", lambda _e: self.destroy())
        self.update_idletasks()
        self._center(master)

    # -- 布局 --------------------------------------------------------
    def _build(self, client_size, note: str) -> None:
        outer = ttk.Frame(self, padding=10)
        outer.pack(fill="both", expand=True)

        head = ttk.Frame(outer)
        head.pack(fill="x")
        self.lbl_state = ttk.Label(head, text="推断状态：—",
                                   font=("Microsoft YaHei UI", 12, "bold"))
        self.lbl_state.pack(side="left")
        size_txt = f"客户区 {client_size[0]}×{client_size[1]}" if client_size else ""
        ttk.Label(head, text=size_txt, font=("Microsoft YaHei UI", 9),
                  foreground="#8a8a8a").pack(side="left", padx=12)

        self.canvas = tk.Canvas(outer, highlightthickness=0, bd=1, relief="solid",
                                background="#101010")
        self.canvas.pack(fill="x", pady=8)

        table = ttk.Frame(outer)
        table.pack(fill="both", expand=True)
        cols = ("label", "score", "threshold", "verdict")
        self.tree = ttk.Treeview(table, columns=cols, show="headings", height=8)
        for col, text, width, anchor in (
            ("label", "模板", 180, "w"),
            ("score", "分数", 90, "center"),
            ("threshold", "阈值", 90, "center"),
            ("verdict", "判定", 160, "w"),
        ):
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor=anchor)
        self.tree.pack(side="left", fill="both", expand=True)
        bar = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        bar.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.tag_configure("hit", foreground="#1e7a3c")
        self.tree.tag_configure("miss", foreground="#8a8a8a")
        self.tree.tag_configure("na", foreground="#c0392b")

        bottom = ttk.Frame(outer)
        bottom.pack(fill="x", pady=(8, 0))
        self.lbl_note = ttk.Label(bottom, text=note, font=("Microsoft YaHei UI", 8),
                                  foreground="#8a8a8a")
        self.lbl_note.pack(side="left")
        ttk.Button(bottom, text="关闭", command=self.destroy).pack(side="right")
        if self.on_refresh is not None:
            ttk.Button(bottom, text="重新截一帧", command=self._refresh).pack(side="right", padx=6)

    def _center(self, master) -> None:
        try:
            x = master.winfo_rootx() + max(0, (master.winfo_width() - self.winfo_width()) // 2)
            y = master.winfo_rooty() + max(0, (master.winfo_height() - self.winfo_height()) // 2)
            self.geometry(f"+{x}+{y}")
        except Exception:
            pass

    # -- 渲染 --------------------------------------------------------
    def _render(self, frame: np.ndarray, result: dict) -> None:
        self.result = result
        rows = result.get("rows") or []
        state = result.get("state", "未知界面")
        self.lbl_state.configure(text=f"推断状态：{state}")
        hit = result.get("hit")
        self.lbl_state.configure(foreground="#1e7a3c" if hit else "#c0392b")

        for item in self.tree.get_children():
            self.tree.delete(item)
        for row in rows:
            name = row["name"]
            label = TEMPLATE_LABELS.get(name, name)
            score = row.get("score", -1)
            if score < 0:
                self.tree.insert("", "end", values=(label, "—", f"{row.get('threshold', 0):.2f}",
                                                   "模板未加载/未启用"), tags=("na",))
                continue
            verdict = "命中 ✓" if row.get("hit") else "未达阈值"
            tag = "hit" if row.get("hit") else "miss"
            self.tree.insert("", "end", tags=(tag,),
                             values=(label, f"{score:.3f}", f"{row['threshold']:.2f}", verdict))

        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        self._photo, _scale = bgr_to_photo(draw_matches(frame, rows),
                                           int(screen_w * 0.55), int(screen_h * 0.42))
        self.canvas.configure(width=self._photo.width(), height=self._photo.height())
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self._photo)

    def _refresh(self) -> None:
        if self.on_refresh is None:
            return
        try:
            fresh = self.on_refresh()
        except Exception as exc:
            self.lbl_note.configure(text=f"重新截图失败：{exc}")
            return
        if not fresh:
            self.lbl_note.configure(text="没能取到新的画面")
            return
        frame, result = fresh
        self._render(frame, result)
        self.lbl_note.configure(text="已刷新")
