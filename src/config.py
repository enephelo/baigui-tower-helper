# -*- coding: utf-8 -*-
"""配置加载：默认值 + config.yaml 深度合并 + 少量取值辅助。

设计取向：配置全部走 dict（不做 dataclass 映射），这样用户往 yaml 里加字段不会被代码丢弃，
后续加状态机分支只要读新键即可。
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

DEFAULTS: dict[str, Any] = {
    "paths": {"assets": "assets", "logs": "logs", "keep_last_logs": 20},
    "window": {
        "title_keywords": ["阴阳师", "Onmyoji"],
        "exclude_keywords": ["爬塔", "控制台"],
        "exe_names": [],
        "prefer_largest": True,
    },
    "capture": {
        "backend": "mss",
        "auto_fallback": True,
        "save_dir": "captures",
        "keep_last": 200,
        "save_on_stop": True,
        "unknown_save_after": 5.0,
    },
    "click": {"jitter_px": 6, "delay_range": [0.25, 0.70], "settle_ms": 400},
    "match": {"gray": True, "default_threshold": 0.82, "templates": {}},
    "flow": {
        "max_runs": 0,
        "max_minutes": 0,
        "duration_stop_after_run": True,
        "battle_poll": [1.0, 2.0],
        "result_poll": [0.6, 1.0],
        "prepare_poll": [0.8, 1.4],
        "stall_timeout": 120,
        "unknown_pause_after": 30,
        "unknown_log_after": 3.0,
        "max_dead_clicks": 6,
        "challenge_cooldown": 3.0,
        "bounty_reject_point": None,
        "buff_choice_action": "disabled",
        "chest_action": "disabled",
    },
    "safe_click_zone": {"x": 0.32, "y": 0.72, "w": 0.36, "h": 0.18},
    "notify": {"bell": True, "message_box": True},
}

# 已下线的旧流程字段（「门票用尽切体力」模式）：旧 config.yaml / profile.yaml 里可能还留着，
# 加载时一律丢弃，免得旧值被当成有效配置继续往下传。状态机不再读取它们。
LEGACY_FLOW_KEYS = ("mode", "on_ticket_empty", "ticket_switch_point")


def _merge(base: dict, override: dict) -> dict:
    """深度合并：override 覆盖 base，嵌套 dict 递归；list/标量整体替换。"""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: Path) -> dict:
    """读 yaml 并与默认值合并。文件缺失/解析失败时抛 FileNotFoundError / ValueError。"""
    path = Path(path)
    if yaml is None:
        raise RuntimeError("缺少 PyYAML，请先执行: python -m pip install -r requirements.txt")
    if not path.is_file():
        raise FileNotFoundError(f"找不到配置文件：{path}")
    with path.open("r", encoding="utf-8") as fp:
        data = yaml.safe_load(fp) or {}
    if not isinstance(data, dict):
        raise ValueError(f"配置文件格式不对（顶层应为映射）：{path}")
    merged = _merge(DEFAULTS, data)
    # 兼容旧 config.yaml：残留的 mode / on_ticket_empty / ticket_switch_point 直接丢弃，不报错也不生效
    flow = merged.get("flow")
    if isinstance(flow, dict):
        for key in LEGACY_FLOW_KEYS:
            flow.pop(key, None)
    return merged


def poll_range(cfg: dict, key: str, fallback: tuple[float, float]) -> tuple[float, float]:
    """取轮询区间，容错：支持只写一个数字。"""
    value = (cfg.get("flow") or {}).get(key)
    if isinstance(value, (int, float)):
        return float(value), float(value)
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        try:
            lo, hi = float(value[0]), float(value[1])
        except (TypeError, ValueError):
            return fallback
        return (lo, hi) if lo <= hi else (hi, lo)
    return fallback


# ----------------------------------------------------------------- 默认配置生成
DEFAULT_CONFIG_NAME = "config.default.yaml"

_FALLBACK_HEADER = """# 百鬼爬塔助手 · 默认配置（程序自动生成）
# 说明：随包的完整注释模板没能读到，这里只写出程序认识的全部默认值。
# 需要带注释的完整版：删掉本文件后重启程序，或到安装目录找 config.default.yaml。
"""


def default_config_template() -> Path | None:
    """随包分发的 config.default.yaml（带注释的完整模板）；找不到返回 None。"""
    from .paths import resource_path

    return resource_path(DEFAULT_CONFIG_NAME)


def write_default_config(path: Path | str) -> Path:
    """在 path 处写一份默认配置，返回实际写入的路径。

    优先复制随包模板（保留注释与排版）；模板缺失时退回 DEFAULTS 序列化。
    写入用「临时文件 + 替换」，避免中途失败留下半个文件。
    """
    from .paths import resource_path  # 局部导入：paths 本身不依赖 config，避免循环

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    template = resource_path(DEFAULT_CONFIG_NAME)
    if template is not None:
        text = template.read_text(encoding="utf-8")
    else:
        if yaml is None:
            raise RuntimeError("缺少 PyYAML，无法生成默认配置")
        body = yaml.safe_dump(DEFAULTS, allow_unicode=True, sort_keys=False, width=100)
        text = _FALLBACK_HEADER + body

    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path


def ensure_config(path: Path | str) -> bool:
    """配置文件不存在就生成一份。返回 True 表示本次新建了文件。

    生成失败会抛 OSError / RuntimeError，由调用方决定怎么提示用户。
    """
    path = Path(path)
    if path.is_file():
        return False
    write_default_config(path)
    return True
