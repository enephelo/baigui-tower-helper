# -*- coding: utf-8 -*-
"""可写目录定位：源码态用项目根目录，打包态（PyInstaller）用 exe 所在目录。

为什么不用 `__file__`：
PyInstaller 打包后 `__file__` 指向 `_MEIPASS` 临时解压目录，进程退出即被清空。
用户数据（profiles/ assets/ logs/ captures/ config.yaml）必须落在 exe 旁边，才能长期留存。
"""

from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打包环境中。"""
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """可写数据根目录。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def app_path(*parts: str) -> Path:
    return app_root().joinpath(*parts)


def resolve_in_root(value: str | Path | None, fallback: str) -> Path:
    """把配置里的相对路径按 app_root 解析；绝对路径原样返回。"""
    path = Path(value or fallback)
    return path if path.is_absolute() else app_root() / path


def resource_root() -> Path:
    """只读资源根目录（图标、默认配置模板）。

    打包态 = sys._MEIPASS（PyInstaller 解包目录），源码态 = 项目根目录。
    这里只放「读」的东西；任何写操作都必须走 app_root()。
    """
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


def resource_path(name: str) -> Path | None:
    """找随包/随仓库分发的只读资源，找不到返回 None（调用方自行降级）。

    搜索顺序：_MEIPASS → 程序目录 → 项目根 → 项目 packaging/。
    后两个是给源码态准备的（素材都放在 packaging/ 下）。
    """
    name = (name or "").strip()
    if not name:
        return None
    for base in (resource_root(), app_root(), app_root() / "packaging"):
        candidate = base / name
        if candidate.is_file():
            return candidate
    return None
