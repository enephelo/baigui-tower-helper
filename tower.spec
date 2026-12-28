# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置 —— 百鬼爬塔助手（--onedir 绿色目录）。

为什么要 onedir 而不是 onefile：
  onefile 每次启动都要把几十 MB 解压到临时目录，界面要等 3~5 秒；
  onedir 启动即开，而且 logs/ captures/ profiles/ config.yaml 就在 exe 旁边，用户能直接看。

用法（或直接双击 build.bat）：
    python -m PyInstaller tower.spec --noconfirm --clean
产物：
    dist/百鬼爬塔助手/百鬼爬塔助手.exe   ← 双击即可（带 UAC 管理员清单）
    dist/百鬼爬塔助手/_internal/        ← 运行时依赖，别删
数据目录（config.yaml / profiles / assets / logs / captures）由 build.bat 调
packaging/stage_dist.py 复制到 exe 同级，程序运行时也只读写那里。
"""

import os
from pathlib import Path

APP_NAME = "百鬼爬塔助手"
ROOT = Path(SPECPATH).resolve()  # noqa: F821 - SPECPATH 由 PyInstaller 注入

ICON = ROOT / "packaging" / "app.ico"
VERSION_FILE = ROOT / "packaging" / "version_info.txt"

# 本项目只用 numpy + opencv + mss + PyYAML + tkinter + winsound，
# 这些是开发机/依赖链里带进来但完全用不到的重型库，排除掉能把体积压下来一大截。
EXCLUDES = [
    "matplotlib",
    "scipy",
    "pandas",
    "IPython",
    "ipykernel",
    "jupyter",
    "jupyter_client",
    "jupyter_core",
    "notebook",
    "nbformat",
    "nbconvert",
    "PyQt5",
    "PyQt6",
    "PySide2",
    "PySide6",
    "pytest",
    "_pytest",
    "PIL",  # 只有开发期生成图标用过，运行时不需要
    "sphinx",
    "docutils",
    "pydirectinput",  # 点击是 ctypes 直调 SendInput，不依赖它
    "pywin32",
    "win32api",
    "win32con",
    "win32gui",
]

a = Analysis(
    ["gui.py"],
    pathex=[str(ROOT)],
    binaries=[],
    # 随包只读资源：默认配置模板（config.yaml 被删时自动重生成）+ 窗口图标
    datas=[
        (str(ROOT / "packaging" / "config.default.yaml"), "."),
        (str(ICON), "."),
    ],
    hiddenimports=["mss", "yaml", "winsound", "cv2", "numpy", "tkinter", "tkinter.ttk", "tkinter.font"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)

# 两类白带的二进制，从 a.binaries 里剔掉：
#   1) opencv 自带的 ffmpeg 视频解码后端（27 MB）—— 只做图片解码 + 模板匹配，不调 VideoCapture；
#   2) pywin32 的残留 DLL/PYD（项目全程 ctypes 直调 Win32，不 import win32*）。
# 剔掉不影响用到的功能；自检里会真跑一次 imdecode 验证。
_DROP_BINARIES = ("opencv_videoio_ffmpeg", "pywin32_system32", "win32pdh")
a.binaries = [
    item for item in a.binaries
    if not any(key in str(item[0]).lower() for key in _DROP_BINARIES)
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,               # UPX 压缩过的 cv2/numpy DLL 容易被杀软误报，别开
    console=False,           # --noconsole：双击不弹黑框
    disable_windowed_traceback=False,  # 真有未捕获异常时弹窗报出来，而不是静默死掉
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ICON) if ICON.is_file() else None,
    version=str(VERSION_FILE) if VERSION_FILE.is_file() else None,
    uac_admin=True,          # --uac-admin：双击即请求管理员，否则点不动管理员运行的游戏
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name=APP_NAME,
)
