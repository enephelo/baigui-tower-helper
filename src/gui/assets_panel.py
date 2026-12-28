# -*- coding: utf-8 -*-
"""素材面板：每个模板一行（缩略图 / 名称 / 尺寸 / 阈值 / 灰度 / 启用 / 上传 / 抓图 / 清除）。"""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from tkinter import ttk

import numpy as np

from ..imageio import imread
from ..profiles import TEMPLATE_ROWS
from .imagery import bgr_to_photo, thumb_photo

_ROW_HINT = 42


class _AssetRow:
    def __init__(self, panel: "AssetsPanel", parent, name: str, label: str, required: bool):
        self.panel = panel
        self.name = name
        self.label = label
        self.required = required
        self.photo = None
        self.spec: dict = {}

        self.var_thr = tk.StringVar(value="0.85")
        self.var_gray = tk.BooleanVar(value=True)
        self.var_enabled = tk.BooleanVar(value=True)

        self.frame = ttk.Frame(parent)
        self.thumb = ttk.Label(self.frame, image=panel.placeholder, anchor="center")
        self.thumb.grid(row=0, column=0, padx=(2, 6), pady=2)

        self.lbl_name = ttk.Label(self.frame, text=label, width=15, anchor="w",
                                  font=("Microsoft YaHei UI", 9, "bold" if required else "normal"))
        self.lbl_name.grid(row=0, column=1, sticky="w")

        self.lbl_meta = ttk.Label(self.frame, text="未设置", width=14, anchor="w",
                                  font=("Microsoft YaHei UI", 8), foreground="#9a9a9a")
        self.lbl_meta.grid(row=0, column=2, sticky="w")

        self.spn_thr = ttk.Spinbox(self.frame, from_=0.50, to=0.99, increment=0.01,
                                   width=5, textvariable=self.var_thr, command=self._on_enable)
        self.spn_thr.grid(row=0, column=3, padx=(4, 0))
        self.spn_thr.bind("<Return>", lambda _e: panel._changed())
        self.spn_thr.bind("<FocusOut>", lambda _e: panel._changed())

        self.chk_gray = ttk.Checkbutton(self.frame, text="灰度", variable=self.var_gray,
                                        command=panel._changed)
        self.chk_gray.grid(row=0, column=4, padx=(6, 0))

        self.chk_enabled = ttk.Checkbutton(self.frame, text="启用", variable=self.var_enabled,
                                           command=self._on_enable)
        self.chk_enabled.grid(row=0, column=5, padx=(4, 0))
        if required:
            self.var_enabled.set(True)
            self.chk_enabled.state(["disabled"])

        self.btn_upload = ttk.Button(self.frame, text="上传", width=4,
                                     command=lambda: panel.on_upload(name))
        self.btn_upload.grid(row=0, column=6, padx=(6, 0))
        self.btn_crop = ttk.Button(self.frame, text="抓图", width=4,
                                   command=lambda: panel.on_crop(name))
        self.btn_crop.grid(row=0, column=7, padx=(3, 0))
        self.btn_clear = ttk.Button(self.frame, text="清除", width=4,
                                    command=lambda: panel.on_clear(name))
        self.btn_clear.grid(row=0, column=8, padx=(3, 2))

        self.frame.columnconfigure(2, weight=1)

    # -- 状态 --------------------------------------------------------
    def _on_enable(self) -> None:
        self._paint_meta()
        self.panel._changed()

    def set_spec(self, spec: dict) -> None:
        self.spec = dict(spec or {})
        try:
            self.var_thr.set(f"{float(self.spec.get('threshold', 0.82)):.2f}")
        except (TypeError, ValueError):
            self.var_thr.set("0.82")
        self.var_gray.set(bool(self.spec.get("gray", True)))
        if self.required:
            self.var_enabled.set(True)
        else:
            self.var_enabled.set(bool(self.spec.get("enabled", True)))

    def refresh(self, assets_dir: Path, client_size: tuple[int, int] | None) -> None:
        path = Path(assets_dir) / f"{self.name}.png"
        exists = path.is_file()
        size = None
        if exists:
            img = imread(path)
            if img is not None:
                size = (img.shape[1], img.shape[0])
            photo = thumb_photo(path, _ROW_HINT)
            if photo is not None:
                self.photo = photo
                self.thumb.configure(image=photo, text="")
        if not exists:
            self.photo = None
            self.thumb.configure(image=self.panel.placeholder, text="")

        self._exists = exists
        self._size = size
        self._client = client_size
        self._paint_meta()

    def _paint_meta(self) -> None:
        exists = getattr(self, "_exists", False)
        size = getattr(self, "_size", None)
        client = getattr(self, "_client", None)
        enabled = self.var_enabled.get()

        if not exists:
            self.lbl_meta.configure(
                text="未设置 · 必需" if self.required else "未设置",
                foreground="#c0392b" if self.required else "#9a9a9a",
            )
            return
        if not enabled:
            self.lbl_meta.configure(text=f"{size[0]}×{size[1]} · 已关闭", foreground="#9a9a9a")
            return

        color = "#1e7a3c"
        text = f"{size[0]}×{size[1]}"
        if client and (size[0] > client[0] or size[1] > client[1]):
            text = f"{size[0]}×{size[1]} · 偏大"
            color = "#c0392b"
        self.lbl_meta.configure(text=text, foreground=color)

    def collect(self) -> dict:
        try:
            threshold = float(self.var_thr.get())
        except (TypeError, ValueError):
            raise ValueError(f"「{self.label}」的阈值不是数字：{self.var_thr.get()!r}")
        threshold = max(0.30, min(0.99, threshold))
        return {
            "file": f"{self.name}.png",
            "threshold": round(threshold, 3),
            "gray": bool(self.var_gray.get()),
            "optional": not self.required,
            "enabled": True if self.required else bool(self.var_enabled.get()),
        }

    def set_editable(self, flag: bool) -> None:
        state = "normal" if flag else "disabled"
        for widget in (self.spn_thr, self.chk_gray, self.btn_upload, self.btn_crop, self.btn_clear):
            widget.configure(state=state)
        if not self.required:
            self.chk_enabled.configure(state=state)


class AssetsPanel(ttk.Frame):
    def __init__(self, master, on_upload, on_crop, on_clear, on_change):
        super().__init__(master)
        self.on_upload = on_upload
        self.on_crop = on_crop
        self.on_clear = on_clear
        self._on_change_cb = on_change
        self.assets_dir: Path = Path(".")
        self.client_size: tuple[int, int] | None = None

        bg = ttk.Style().lookup("TFrame", "background") or "#f0f0f0"
        self.placeholder, _ = bgr_to_photo(np.full((_ROW_HINT, _ROW_HINT, 3), 0xE6, np.uint8))

        head = ttk.Frame(self)
        head.pack(fill="x", padx=6, pady=(0, 4))
        ttk.Label(head, text="模板素材", font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
        ttk.Label(head, text="截图被缩放/压缩会导致匹配失败，优先用「抓图」",
                  font=("Microsoft YaHei UI", 8), foreground="#8a8a8a").pack(side="left", padx=8)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(body, highlightthickness=0, bd=0, bg=bg)
        self.vbar = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vbar.pack(side="right", fill="y")

        self.inner = ttk.Frame(self.canvas)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.columnconfigure(0, weight=1)
        self.inner.bind("<Configure>",
                        lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure(self._win, width=e.width))
        self.bind_all("<MouseWheel>", self._wheel, add="+")

        self.rows: dict[str, _AssetRow] = {}
        for index, (name, label, required, _thr) in enumerate(TEMPLATE_ROWS):
            row = _AssetRow(self, self.inner, name, label, required)
            row.frame.grid(row=index, column=0, sticky="ew", padx=2, pady=0)
            self.rows[name] = row

    # -- 滚动 --------------------------------------------------------
    def _wheel(self, event) -> None:
        widget = self.winfo_containing(event.x_root, event.y_root)
        while widget is not None and widget is not self:
            widget = getattr(widget, "master", None)
        if widget is not self:
            return
        first, last = self.canvas.yview()
        if first <= 0.0 and last >= 1.0:
            return
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    # -- 对外 --------------------------------------------------------
    def load(self, assets_dir: Path, templates: dict, client_size=None) -> None:
        self.assets_dir = Path(assets_dir)
        self.client_size = client_size
        for name, row in self.rows.items():
            row.set_spec(templates.get(name) or {})
            row.refresh(self.assets_dir, client_size)

    def refresh_row(self, name: str) -> None:
        row = self.rows.get(name)
        if row is not None:
            row.refresh(self.assets_dir, self.client_size)

    def set_client_size(self, size) -> None:
        self.client_size = size
        for name in self.rows:
            self.refresh_row(name)

    def collect(self) -> dict:
        return {name: row.collect() for name, row in self.rows.items()}

    def set_editable(self, flag: bool) -> None:
        for row in self.rows.values():
            row.set_editable(flag)

    def _changed(self) -> None:
        if self._on_change_cb:
            self._on_change_cb()
