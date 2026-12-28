# -*- coding: utf-8 -*-
"""打包收尾：把初始运行所需的数据文件摆到 exe 旁边。

build.bat 会在两个时机调用本脚本：

    python packaging/stage_dist.py --backup   # 打包前：备份上一次 dist 里的用户数据
    python packaging/stage_dist.py            # 打包后：铺 config.yaml / profiles / 空目录
    python packaging/stage_dist.py --ci       # CI 用：只校验 exe + _internal，不铺用户数据

为什么必须放在 exe 同级：
程序用 src/paths.py 的 app_root() 定位可写目录，打包态取的是 sys.executable 的目录
（不是 _MEIPASS）。这样用户改配置、换素材、看日志都在安装目录里，不会随临时解压目录一起消失。
"""

from __future__ import annotations

import argparse
import shutil
import sys
from datetime import datetime
from pathlib import Path

APP_NAME = "百鬼爬塔助手"
ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist" / APP_NAME
TEMPLATE = ROOT / "packaging" / "config.default.yaml"
SOURCE_PROFILES = ROOT / "profiles"

# 初始就要存在的空目录（程序自己也会建，这里先摆好让用户一眼看到该往哪放东西）
EMPTY_DIRS = ("assets", "logs", "captures")
# 打包前需要保住、不能被 PyInstaller 清掉的用户数据
USER_DATA = ("config.yaml", "profiles", "logs", "captures")


def log(text: str = "") -> None:
    print(text, flush=True)


def human(nbytes: int) -> str:
    value = float(nbytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} GB"


def dir_size(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


# --------------------------------------------------------------------- 备份
def backup_previous() -> int:
    """上一次 dist 里已经有 config.yaml / profiles 的话，先整份备份，避免重打包把用户素材清掉。"""
    if not DIST.is_dir():
        log("[备份] dist 还不存在，跳过")
        return 0
    present = [name for name in USER_DATA if (DIST / name).exists()]
    if not present:
        log("[备份] dist 里没有用户数据，跳过")
        return 0

    target = ROOT / "backup" / f"dist_data_{datetime.now():%Y%m%d_%H%M%S}"
    target.mkdir(parents=True, exist_ok=True)
    for name in present:
        src = DIST / name
        dst = target / name
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            shutil.copy2(src, dst)
    log(f"[备份] 已把上次的 {'、'.join(present)} 备份到：{target}")
    return 0


# --------------------------------------------------------------------- 铺目录
def copy_profiles() -> list[str]:
    """复制活动方案。跳过 .trash 和「一个素材都没有」的空方案（多半是测试残留）。"""
    if not SOURCE_PROFILES.is_dir():
        log("[方案] 项目里没有 profiles/，只建空目录")
        (DIST / "profiles").mkdir(parents=True, exist_ok=True)
        return []

    kept: list[str] = []
    skipped: list[str] = []
    (DIST / "profiles").mkdir(parents=True, exist_ok=True)
    for item in sorted(SOURCE_PROFILES.iterdir()):
        if not item.is_dir() or item.name.startswith("."):
            continue
        if not (item / "profile.yaml").is_file():
            skipped.append(item.name)
            continue
        if not any(p.suffix.lower() == ".png" for p in item.iterdir() if p.is_file()):
            skipped.append(item.name)
            continue
        shutil.copytree(item, DIST / "profiles" / item.name, dirs_exist_ok=True)
        kept.append(item.name)

    log(f"[方案] 已复制：{'、'.join(kept) if kept else '（无）'}")
    if skipped:
        log(f"[方案] 跳过（空方案/非方案目录）：{'、'.join(skipped)}")
    return kept


def stage() -> int:
    exe = DIST / f"{APP_NAME}.exe"
    if not exe.is_file():
        log(f"[失败] 没找到 {exe}，先成功跑完 PyInstaller 再执行本脚本")
        return 1

    if not TEMPLATE.is_file():
        log(f"[失败] 缺少配置模板：{TEMPLATE}")
        return 1

    # 1) config.yaml：整份覆盖成「干净的初始配置」（不带开发机的窗口位置/调试参数）
    shutil.copyfile(TEMPLATE, DIST / "config.yaml")
    log(f"[配置] 已放置初始 config.yaml（{human((DIST / 'config.yaml').stat().st_size)}）")

    # 2) 空目录
    for name in EMPTY_DIRS:
        (DIST / name).mkdir(parents=True, exist_ok=True)
    log(f"[目录] 已建好：{'、'.join(EMPTY_DIRS)}")

    # 3) 活动方案
    kept = copy_profiles()

    # 4) 自检：exe 在、方案素材齐、_internal 在
    problems: list[str] = []
    if not (DIST / "_internal").is_dir():
        problems.append("缺少 _internal/（运行时依赖目录）")
    if not kept:
        problems.append("没有任何可用方案（profiles/ 下至少要有一个带素材的方案）")
    else:
        default_dir = DIST / "profiles" / (kept[0])
        for name in ("btn_challenge.png", "in_battle.png", "result_win.png"):
            if not (default_dir / name).is_file():
                problems.append(f"方案「{kept[0]}」缺少必需素材 {name}")

    log("")
    log("发布目录内容：")
    for item in sorted(DIST.iterdir(), key=lambda p: (p.is_file(), p.name)):
        if item.is_dir():
            log(f"  {item.name}/{' ' * max(1, 22 - len(item.name))}{human(dir_size(item)):>9}")
        else:
            log(f"  {item.name:<22}{human(item.stat().st_size):>9}")
    log("")
    log(f"总计：{human(dir_size(DIST))}   可执行文件：{exe}")
    log(f"启动：双击 {exe.name}（会弹 UAC 请求管理员权限）；自检：{exe.name} --selftest")

    if problems:
        log("")
        for text in problems:
            log(f"[失败] {text}")
        return 1
    return 0


# --------------------------------------------------------------------- CI 校验
def verify_ci() -> int:
    """CI 打包收尾：只校验 PyInstaller 产物完整且干净，不铺任何用户数据。

    干净仓库里没有 profiles/、assets/、logs/、captures/，也不需要开发机的模板素材。
    发布包只保留 exe + _internal/；config.yaml / profiles / logs 等由程序首次启动时自建。
    """
    exe = DIST / f"{APP_NAME}.exe"
    internal = DIST / "_internal"
    problems: list[str] = []

    if not exe.is_file():
        problems.append(f"缺少可执行文件：{exe}")
    if not internal.is_dir():
        problems.append("缺少 _internal/（运行时依赖目录）")
    else:
        for name in ("config.default.yaml", "app.ico"):
            if not (internal / name).is_file():
                problems.append(f"_internal/ 缺少随包资源 {name}")

    allowed = {f"{APP_NAME}.exe", "_internal"}
    present = {item.name for item in DIST.iterdir()} if DIST.is_dir() else set()
    extra = sorted(present - allowed)
    if extra:
        problems.append(f"产物目录混入非程序文件：{'、'.join(extra)}")

    if DIST.is_dir():
        dirty = [
            str(item.relative_to(DIST))
            for item in DIST.rglob("*")
            if item.is_file()
            and (
                item.suffix.lower() in {".log", ".tmp", ".bak"}
                or item.name in {"config.yaml", ".selftest_write.tmp"}
            )
        ]
        if dirty:
            problems.append("产物目录存在运行痕迹/临时文件：" + "、".join(dirty[:10]))
        log(f"[校验] 顶层内容：{'、'.join(sorted(present)) or '（空）'}")
        log(f"[校验] 总计：{human(dir_size(DIST))}   可执行文件：{exe}")

    if problems:
        log("")
        for text in problems:
            log(f"[失败] {text}")
        return 1
    log("[校验] 产物干净：仅 exe + _internal/，未铺设 config.yaml / profiles / logs / captures / assets")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="把初始数据文件铺到 dist 目录")
    parser.add_argument("--backup", action="store_true", help="只做「打包前备份用户数据」")
    parser.add_argument("--ci", action="store_true", help="CI 用：只校验产物完整且干净（不铺用户数据）")
    args = parser.parse_args()
    if args.backup:
        return backup_previous()
    if args.ci:
        return verify_ci()
    return stage()


if __name__ == "__main__":
    sys.exit(main())
