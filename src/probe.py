# -*- coding: utf-8 -*-
"""单帧识别（dry-run）：只截图 + 匹配，绝不点击。"""

from __future__ import annotations

from .matcher import TemplateMatcher
from .profiles import TEMPLATE_LABELS

# 能映射成状态机的三个模板（与 state_machine._STATE_TEMPLATES 一致）
STATE_TEMPLATES = ("result_win", "in_battle", "btn_challenge")
STATE_BY_TEMPLATE = {
    "btn_challenge": "准备界面",
    "in_battle": "战斗中",
    "result_win": "结算界面",
}


def probe(matcher: TemplateMatcher, frame=None) -> dict:
    """对当前帧做一次全模板匹配。返回 {"rows": [...], "state": str, "hit": str|None}。"""
    if frame is not None:
        matcher.set_frame(frame)
    rows = matcher.match_all()

    hits = [r for r in rows if r["name"] in STATE_TEMPLATES and r["hit"]]
    if hits:
        best = max(hits, key=lambda r: r["score"])
        state, hit_name = STATE_BY_TEMPLATE[best["name"]], best["name"]
    else:
        best_any = max(rows, key=lambda r: r["score"], default=None)
        state = "未知界面"
        hit_name = None
        if best_any and best_any["score"] > 0:
            state = f"未知界面（最高 {TEMPLATE_LABELS.get(best_any['name'], best_any['name'])} "
            state += f"{best_any['score']:.2f} 未达阈值 {best_any['threshold']:.2f}）"

    return {"rows": rows, "state": state, "hit": hit_name}
