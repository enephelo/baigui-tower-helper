# -*- coding: utf-8 -*-
"""图形界面状态的持久化：写在 config.yaml 顶层的 `gui:` 段。

为什么单独一段而不是散回各字段：
config.yaml 是用户手写的、带大量注释的配置文件。逐键改写很容易把注释和排版弄乱；
而整段替换 `gui:` 块既能保留其余内容，又能让“界面记住上次选择”这件事只在 GUI 侧生效。
"""

from __future__ import annotations

import os
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

GUI_KEY = "gui"

DEFAULT_GUI_STATE = {
    "profile": "",
    "window_keywords": ["阴阳师", "Onmyoji"],
    "max_runs": 0,
    "max_minutes": 0,
    "duration_stop_after_run": True,
    "auto_shutdown": False,
    "alert_sound": True,
    "shutdown_countdown": 60,
    "geometry": "",
}


def load_gui_state(cfg_path: Path) -> dict:
    """读取 `gui:` 段；不存在或解析失败时返回空 dict（调用方自己兜默认值）。"""
    cfg_path = Path(cfg_path)
    if yaml is None or not cfg_path.is_file():
        return {}
    try:
        with cfg_path.open("r", encoding="utf-8") as fp:
            data = yaml.safe_load(fp) or {}
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    state = data.get(GUI_KEY)
    return state if isinstance(state, dict) else {}


def _dump_block(state: dict) -> str:
    body = yaml.safe_dump(
        {GUI_KEY: state},
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=100,
    )
    return body if body.endswith("\n") else body + "\n"


def _find_block(lines: list[str]) -> tuple[int, int] | None:
    """定位顶层 `gui:` 块的 [start, end) 行号。"""
    gui_index = None
    for i, line in enumerate(lines):
        if line.startswith(f"{GUI_KEY}:"):
            gui_index = i
            break
    if gui_index is None:
        return None

    end = gui_index + 1
    while end < len(lines):
        line = lines[end]
        if line.strip() == "" or line[:1] in (" ", "\t", "#"):
            end += 1
            continue
        break

    start = gui_index
    while start > 0 and lines[start - 1].strip() == "":  # 连带吃掉上面的空行，避免越写越长
        start -= 1
    return start, end


def save_gui_state(cfg_path: Path, state: dict) -> bool:
    """把 `gui:` 段整体替换/追加到 config.yaml 末尾。成功返回 True。"""
    if yaml is None:
        return False
    cfg_path = Path(cfg_path)
    try:
        text = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else ""
    except OSError:
        return False

    lines = text.splitlines()
    block = _dump_block(state)
    span = _find_block(lines)
    if span is None:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("# 以下由图形界面自动写入（gui.py），记录上次的界面选择")
        lines.extend(block.splitlines())
        new_text = "\n".join(lines) + "\n"
    else:
        start, end = span
        new_text = "\n".join(lines[:start] + block.splitlines() + lines[end:]) + "\n"

    tmp = cfg_path.with_suffix(cfg_path.suffix + ".tmp")
    try:
        tmp.write_text(new_text, encoding="utf-8")
        os.replace(tmp, cfg_path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False
    return True
