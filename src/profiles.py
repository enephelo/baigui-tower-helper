# -*- coding: utf-8 -*-
"""活动方案（Profile）管理。

目录约定::

    profiles/
      默认/
        profile.yaml      # 该活动的模板阈值/流程参数/安全区
        btn_challenge.png
        in_battle.png
        result_win.png
        ...（可选弹窗素材）

每个方案自带素材，切换方案就等于换一整套识别模板 —— 不同活动的按钮位置/配色差别很大，
共用一套素材必然互相误匹配，所以必须按活动隔离。
"""

from __future__ import annotations

import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .config import LEGACY_FLOW_KEYS

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

# (模板名, 中文标签, 是否必需, 默认阈值)
TEMPLATE_ROWS: tuple[tuple[str, str, bool, float], ...] = (
    ("btn_challenge", "挑战按钮", True, 0.85),
    ("in_battle", "战斗标志", True, 0.80),
    ("result_win", "结算特征", True, 0.82),
    ("popup_bounty_invite", "悬赏封印弹窗", False, 0.80),
    ("popup_ticket_empty", "门票不足提示", False, 0.80),
    ("popup_stamina_empty", "体力不足提示", False, 0.80),
    ("popup_buff_choice", "Buff 三选一", False, 0.80),
    ("popup_chest", "宝箱 / 开箱", False, 0.80),
)

TEMPLATE_LABELS = {name: label for name, label, _, _ in TEMPLATE_ROWS}
REQUIRED_TEMPLATES = tuple(name for name, _, required, _ in TEMPLATE_ROWS if required)

# Buff / 宝箱默认不启用：活动里没有这个机制时，多一个模板就多一份误判风险
DEFAULT_DISABLED = {"popup_buff_choice", "popup_chest"}

DEFAULT_FLOW = {
    "bounty_reject_point": None,
    "buff_choice_action": "disabled",
    "chest_action": "disabled",
    "stall_timeout": 120,
    "unknown_pause_after": 30,
    "max_dead_clicks": 6,
    "challenge_cooldown": 3.0,
}

DEFAULT_SAFE_ZONE = {"x": 0.32, "y": 0.72, "w": 0.36, "h": 0.18}

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def valid_name(name: str) -> tuple[bool, str]:
    name = (name or "").strip()
    if not name:
        return False, "方案名不能为空"
    if len(name) > 40:
        return False, "方案名不要超过 40 个字符"
    if _INVALID_CHARS.search(name) or name in (".", ".."):
        return False, '方案名不能包含 < > : " / \\ | ? * 等字符'
    return True, ""


def default_templates() -> dict[str, dict]:
    out: dict[str, dict] = {}
    for name, _label, required, threshold in TEMPLATE_ROWS:
        out[name] = {
            "file": f"{name}.png",
            "threshold": threshold,
            "gray": True,
            "optional": not required,
            "enabled": name not in DEFAULT_DISABLED,
        }
    return out


@dataclass
class Profile:
    name: str
    dir: Path

    @property
    def yaml_path(self) -> Path:
        return self.dir / "profile.yaml"

    @property
    def assets_dir(self) -> Path:
        return self.dir


class ProfileStore:
    def __init__(self, root: Path, logger=None):
        self.root = Path(root)
        self.log = logger
        self.root.mkdir(parents=True, exist_ok=True)

    # -- 查询 --------------------------------------------------------
    def list(self) -> list[str]:
        if not self.root.is_dir():
            return []
        names = [
            p.name for p in self.root.iterdir()
            if p.is_dir() and not p.name.startswith(".") and (p / "profile.yaml").is_file()
        ]
        return sorted(names, key=lambda n: (n != "默认", n))

    def exists(self, name: str) -> bool:
        return Profile(name, self.root / name).yaml_path.is_file()

    def get(self, name: str) -> Profile:
        return Profile(name, self.root / name)

    def ensure_default(self, seed_assets: Path | None = None) -> str:
        """没有任何方案时创建「默认」，并把项目自带 assets/ 里的素材拷进去。"""
        names = self.list()
        if names:
            return "默认" if "默认" in names else names[0]
        profile = self.create("默认", seed_assets=seed_assets)
        return profile.name

    # -- 增删 --------------------------------------------------------
    def create(self, name: str, seed_assets: Path | None = None) -> Profile:
        name = (name or "").strip()
        ok, msg = valid_name(name)
        if not ok:
            raise ValueError(msg)
        profile = Profile(name, self.root / name)
        if profile.dir.exists():
            raise FileExistsError(f"方案「{name}」已存在")
        profile.dir.mkdir(parents=True)

        templates = default_templates()
        if seed_assets and Path(seed_assets).is_dir():
            for item in Path(seed_assets).iterdir():
                if item.is_file() and item.suffix.lower() == ".png":
                    try:
                        shutil.copy2(item, profile.dir / item.name)
                    except OSError:
                        continue
        data = {
            "name": name,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "templates": templates,
            "flow": dict(DEFAULT_FLOW),
            "safe_click_zone": dict(DEFAULT_SAFE_ZONE),
        }
        self.save(name, data)
        if self.log:
            self.log.info("已创建活动方案：%s（%s）", name, profile.dir)
        return profile

    def delete(self, name: str) -> Path:
        """移到 profiles/.trash/ 而不是直接删，误删还能捞回来。"""
        profile = self.get(name)
        if not profile.dir.is_dir():
            raise FileNotFoundError(f"方案「{name}」不存在")
        trash = self.root / ".trash"
        trash.mkdir(exist_ok=True)
        target = trash / f"{name}_{time.strftime('%Y%m%d_%H%M%S')}"
        shutil.move(str(profile.dir), str(target))
        if self.log:
            self.log.warning("方案「%s」已移到回收目录：%s", name, target)
        return target

    def rename(self, old: str, new: str) -> Profile:
        ok, msg = valid_name(new)
        if not ok:
            raise ValueError(msg)
        src, dst = self.get(old), self.get(new)
        if dst.dir.exists():
            raise FileExistsError(f"方案「{new}」已存在")
        shutil.move(str(src.dir), str(dst.dir))
        data = self.load(new)
        data["name"] = new
        self.save(new, data)
        return dst

    # -- 读写 --------------------------------------------------------
    def load(self, name: str) -> dict:
        profile = self.get(name)
        data: dict = {}
        if profile.yaml_path.is_file():
            try:
                with profile.yaml_path.open("r", encoding="utf-8") as fp:
                    loaded = yaml.safe_load(fp) or {}
                if isinstance(loaded, dict):
                    data = loaded
            except Exception as exc:  # 坏文件不阻塞启动，按默认值跑
                if self.log:
                    self.log.warning("方案 %s 的 profile.yaml 解析失败：%s", name, exc)

        templates = default_templates()
        for tname, raw in (data.get("templates") or {}).items():
            if tname not in templates or not isinstance(raw, dict):
                continue
            merged = dict(templates[tname])
            merged.update({k: v for k, v in raw.items() if v is not None})
            merged["file"] = raw.get("file") or f"{tname}.png"
            try:
                merged["threshold"] = float(merged["threshold"])
            except (TypeError, ValueError):
                merged["threshold"] = templates[tname]["threshold"]
            merged["gray"] = bool(merged.get("gray", True))
            merged["optional"] = tname not in REQUIRED_TEMPLATES
            merged["enabled"] = bool(merged.get("enabled", True))
            templates[tname] = merged

        flow = dict(DEFAULT_FLOW)
        # 旧 profile.yaml 里可能还留着已下线的 mode / on_ticket_empty / ticket_switch_point：
        # 忽略它们（不报错），保存时也不会再写出去
        flow.update({
            k: v for k, v in (data.get("flow") or {}).items()
            if k not in LEGACY_FLOW_KEYS
        })
        zone = dict(DEFAULT_SAFE_ZONE)
        zone.update(data.get("safe_click_zone") or {})

        return {
            "name": name,
            "updated": data.get("updated") or "",
            "templates": templates,
            "flow": flow,
            "safe_click_zone": zone,
        }

    def save(self, name: str, data: dict) -> None:
        profile = self.get(name)
        profile.dir.mkdir(parents=True, exist_ok=True)
        flow = {
            k: v for k, v in (data.get("flow") or dict(DEFAULT_FLOW)).items()
            if k not in LEGACY_FLOW_KEYS
        }
        payload = {
            "name": name,
            "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
            "templates": data.get("templates") or default_templates(),
            "flow": flow,
            "safe_click_zone": data.get("safe_click_zone") or dict(DEFAULT_SAFE_ZONE),
        }
        with profile.yaml_path.open("w", encoding="utf-8") as fp:
            yaml.safe_dump(payload, fp, allow_unicode=True, sort_keys=False, default_flow_style=False)

    # -- 素材 --------------------------------------------------------
    def asset_path(self, name: str, template: str) -> Path:
        return self.get(name).assets_dir / f"{template}.png"

    def templates_from_files(self, name: str) -> dict[str, dict]:
        """按目录里实际存在的 PNG 更新 enabled 状态（供界面展示用）。"""
        data = self.load(name)
        folder = self.get(name).assets_dir
        for tname, spec in data["templates"].items():
            spec["exists"] = (folder / spec["file"]).is_file()
        return data
