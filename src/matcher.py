# -*- coding: utf-8 -*-
"""OpenCV 模板匹配：多模板、灰度/彩色、可选 ROI、匹配矩形内随机取点。"""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .imageio import imread


@dataclass
class Match:
    name: str
    score: float
    x: int
    y: int
    w: int
    h: int

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.w, self.h

    def point(self, margin: float = 0.2) -> tuple[int, int]:
        """矩形内随机取点（内缩 margin，避免压到边缘）。"""
        mx, my = int(self.w * margin), int(self.h * margin)
        x0, x1 = self.x + mx, self.x + self.w - mx
        y0, y1 = self.y + my, self.y + self.h - my
        return random.randint(x0, max(x0, x1 - 1)), random.randint(y0, max(y0, y1 - 1))


class TemplateMatcher:
    """一次 set_frame 后可对多个模板反复 match（灰度图只算一次）。"""

    def __init__(self, match_cfg: dict, assets_dir: Path, logger):
        match_cfg = match_cfg or {}
        self.assets_dir = Path(assets_dir)
        self.log = logger
        self.specs: dict[str, dict] = match_cfg.get("templates") or {}
        self.default_threshold = float(match_cfg.get("default_threshold", 0.82))
        self.default_gray = bool(match_cfg.get("gray", True))

        self.templates: dict[str, np.ndarray] = {}
        self.is_gray: dict[str, bool] = {}
        self.thresholds: dict[str, float] = {}
        self.rois: dict[str, tuple[float, float, float, float] | None] = {}

        self._frame: np.ndarray | None = None
        self._gray_frame: np.ndarray | None = None

    # -- 加载 --------------------------------------------------------
    def load(self) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """加载全部模板。返回 (缺少的必需素材, 缺少的可选素材)，元素为 (模板名, 文件名/原因)。"""
        missing_required: list[tuple[str, str]] = []
        missing_optional: list[tuple[str, str]] = []
        # 允许在同一实例上重复 load（切换活动方案后重新加载），先清空旧状态
        self.templates.clear()
        self.is_gray.clear()
        self.thresholds.clear()
        self.rois.clear()
        self._frame = None
        self._gray_frame = None

        for name, raw in self.specs.items():
            spec = raw or {}
            if not spec.get("enabled", True):
                continue
            filename = spec.get("file") or f"{name}.png"
            path = self.assets_dir / filename
            optional = bool(spec.get("optional", False))
            bucket = missing_optional if optional else missing_required

            if not path.is_file():
                bucket.append((name, filename))
                continue

            gray = bool(spec.get("gray", self.default_gray))
            img = imread(path, cv2.IMREAD_GRAYSCALE if gray else cv2.IMREAD_COLOR)
            if img is None:
                bucket.append((name, f"{filename}（无法解析，可能不是有效 PNG）"))
                continue

            self.templates[name] = img
            self.is_gray[name] = gray
            self.thresholds[name] = float(spec.get("threshold", self.default_threshold))

            roi = spec.get("roi")
            if isinstance(roi, (list, tuple)) and len(roi) == 4:
                self.rois[name] = tuple(float(v) for v in roi)  # type: ignore[assignment]
            else:
                self.rois[name] = None

        if self.templates:
            self.log.info("模板已加载 %d 个：%s", len(self.templates), ", ".join(sorted(self.templates)))
        return missing_required, missing_optional

    # -- 查询 --------------------------------------------------------
    def has(self, name: str) -> bool:
        return name in self.templates

    def threshold(self, name: str) -> float:
        return self.thresholds.get(name, self.default_threshold)

    def template_size(self, name: str) -> tuple[int, int]:
        tpl = self.templates.get(name)
        return (0, 0) if tpl is None else (tpl.shape[1], tpl.shape[0])

    # -- 匹配 --------------------------------------------------------
    def set_frame(self, frame_bgr: np.ndarray) -> None:
        self._frame = frame_bgr
        self._gray_frame = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)

    def match(self, name: str) -> Match | None:
        """返回最佳匹配（即使低于阈值也返回，便于日志与调试）；模板不可用时返回 None。"""
        tpl = self.templates.get(name)
        frame = self._frame
        if tpl is None or frame is None:
            return None

        src = self._gray_frame if self.is_gray[name] else frame
        ox, oy = 0, 0
        roi = self.rois.get(name)
        if roi:
            h, w = src.shape[:2]
            rx, ry = int(roi[0] * w), int(roi[1] * h)
            rw, rh = int(roi[2] * w), int(roi[3] * h)
            rx, ry = max(0, rx), max(0, ry)
            rw, rh = min(w - rx, rw), min(h - ry, rh)
            if rw <= 0 or rh <= 0:
                return Match(name, 0.0, 0, 0, 0, 0)
            src = src[ry:ry + rh, rx:rx + rw]
            ox, oy = rx, ry

        th, tw = tpl.shape[:2]
        if src.shape[0] < th or src.shape[1] < tw:
            return Match(name, 0.0, ox, oy, tw, th)

        result = cv2.matchTemplate(src, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        return Match(name, float(max_val), ox + max_loc[0], oy + max_loc[1], tw, th)

    def hit(self, name: str) -> Match | None:
        """只在达到阈值时返回。"""
        m = self.match(name)
        if m is None or m.score < self.threshold(name):
            return None
        return m

    def best_of(self, names: list[str]) -> tuple[str, Match] | None:
        """在若干模板里取分数最高的一个（含未达阈值的，用于 dry-run 展示）。"""
        best: tuple[str, Match] | None = None
        for name in names:
            m = self.match(name)
            if m is None:
                continue
            if best is None or m.score > best[1].score:
                best = (name, m)
        return best

    def match_all(self) -> list[dict]:
        """对所有已加载模板算一遍分数（给界面/单帧自检用，不做任何点击）。

        必需模板排前面，其余按名称排序。score 为 -1 表示模板不可用。
        """
        from .profiles import REQUIRED_TEMPLATES

        order = {name: i for i, name in enumerate(REQUIRED_TEMPLATES)}
        names = sorted(self.templates, key=lambda n: (order.get(n, 99), n))
        rows: list[dict] = []
        for name in names:
            m = self.match(name)
            if m is None:
                rows.append({"name": name, "score": -1.0, "threshold": self.threshold(name),
                             "rect": None, "hit": False, "size": self.template_size(name)})
                continue
            rows.append({
                "name": name,
                "score": m.score,
                "threshold": self.threshold(name),
                "rect": m.rect,
                "hit": m.score >= self.threshold(name),
                "size": self.template_size(name),
            })
        return rows
