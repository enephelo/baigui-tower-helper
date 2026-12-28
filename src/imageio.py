# -*- coding: utf-8 -*-
"""图片读取（绕开 cv2 的非 ASCII 路径限制）。

OpenCV 在 Windows 上用的是 ANSI 版文件接口，`cv2.imread("profiles/默认/xx.png")`
会直接返回 None —— 而活动方案名天然是中文。这里统一改成「Python 读字节 → imdecode」。
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


def imread(path: Path | str, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """按字节解码图片；读不到或不是有效图片时返回 None。"""
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except (OSError, ValueError):
        return None
    if data.size == 0:
        return None
    img = cv2.imdecode(data, flags)
    return img


def imread_gray(path: Path | str) -> np.ndarray | None:
    return imread(path, cv2.IMREAD_GRAYSCALE)
