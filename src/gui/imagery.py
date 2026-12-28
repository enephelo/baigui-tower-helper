# -*- coding: utf-8 -*-
"""numpy 图像 ↔ tkinter 显示。

Tk 8.6 自带 PNG 解码，不必引入 Pillow：
numpy(BGR) → 临时 PNG → PhotoImage。临时文件读完即删，PhotoImage 已把像素留在内存里。
"""

from __future__ import annotations

import os
import tempfile
import tkinter as tk
from pathlib import Path

import cv2
import numpy as np

from ..imageio import imread
from ..winio import save_png


def bgr_to_photo(frame: np.ndarray, max_w: int | None = None,
                 max_h: int | None = None) -> tuple[tk.PhotoImage, float]:
    """把 BGR 图转成 PhotoImage，必要时等比缩小。返回 (图片, 实际缩放比)。"""
    h, w = frame.shape[:2]
    if w <= 0 or h <= 0:
        raise ValueError("空图像")

    scale = 1.0
    if max_w and w > max_w:
        scale = min(scale, max_w / w)
    if max_h and h > max_h:
        scale = min(scale, max_h / h)

    img = frame
    if scale < 0.999:
        img = cv2.resize(frame, (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                         interpolation=cv2.INTER_AREA)
    actual = img.shape[1] / w

    fd, tmp = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        if not save_png(Path(tmp), img):
            raise RuntimeError("PNG 编码失败")
        photo = tk.PhotoImage(file=tmp)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    return photo, actual


def thumb_photo(path: Path, box: int = 44) -> tk.PhotoImage | None:
    """缩略图：只缩小不放大，保持长边不超过 box。"""
    img = imread(path, cv2.IMREAD_COLOR)
    if img is None:
        return None
    h, w = img.shape[:2]
    scale = min(box / max(1, w), box / max(1, h), 1.0)
    if scale < 1.0:
        img = cv2.resize(img, (max(1, int(w * scale)), max(1, int(h * scale))),
                         interpolation=cv2.INTER_AREA)
    photo, _ = bgr_to_photo(img)
    return photo


def draw_matches(frame: np.ndarray, rows: list[dict]) -> np.ndarray:
    """在截图上画出每个模板的最佳匹配框（命中绿色、未命中灰色）。"""
    img = frame.copy()
    for row in rows:
        rect = row.get("rect")
        if not rect:
            continue
        x, y, w, h = rect
        if w <= 0 or h <= 0:
            continue
        color = (60, 200, 60) if row.get("hit") else (150, 150, 150)
        cv2.rectangle(img, (x, y), (x + w, y + h), color, 2)
        label = f"{row['name']} {row['score']:.2f}" if row.get("score", -1) >= 0 else row["name"]
        ty = y - 8 if y > 16 else y + h + 16
        cv2.putText(img, label, (x, ty), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 1, cv2.LINE_AA)
    return img
