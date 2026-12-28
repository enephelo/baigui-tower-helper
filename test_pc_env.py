#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_pc_env.py —— 阴阳师 PC 桌面端自动化 · 第 1 步：环境自检

本脚本只做“能不能干活”的验证，不包含任何爬塔业务逻辑：
  1. 开启进程 DPI 感知（Per-Monitor v2），避免 Windows 125% / 150% 缩放导致截图与点击坐标错位
  2. 按标题关键字枚举窗口，选中游戏主窗口（支持多候选、按客户区面积择优）
  3. 窗口状态检查：最小化 / 前台 / 提权差异（游戏以管理员运行时普通权限点击会被 UIPI 拦掉）
  4. 只截取“客户区”画面并落盘，同时做黑屏检测；mss 抓到纯色时自动用 PrintWindow 兜底对比
  5. 在客户区内做一次带随机偏移的真实点击，用点击前后的帧差异判断“点击是否真的生效”

用法:
  python test_pc_env.py                  # 完整自检（会真点一下，请停在安全界面）
  python test_pc_env.py --dry-run        # 只截图、不点击
  python test_pc_env.py --click 960,540  # 指定客户区相对像素坐标点击
  python test_pc_env.py --list           # 只列出当前可见窗口，帮你找标题关键字
  python test_pc_env.py --config other.yaml

退出码:
  0 = 全部通过    1 = 通过但有警告（需要人看一眼）    2 = 关键项失败（不要继续写业务逻辑）

合规边界: 只用图像识别 + 系统级模拟鼠标，不读写游戏内存、不拦截修改封包。
"""

from __future__ import annotations

import argparse
import ctypes
import os
import random
import struct
import sys
import time
import unicodedata
import zlib
from ctypes import wintypes as wt
from datetime import datetime
from pathlib import Path

IS_WIN = sys.platform == "win32"
HERE = Path(__file__).resolve().parent

# ---------------------------------------------------------------- 可选依赖
try:
    import numpy as np
except ImportError:  # noqa: N816
    np = None

try:
    import mss
except ImportError:
    mss = None

try:
    import yaml
except ImportError:
    yaml = None


# ---------------------------------------------------------------- 日志
_LOG_FP = None


def log(msg: str = "") -> None:
    """同时输出到控制台与日志文件。"""
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:  # 老终端编码兜底
        print(msg.encode("utf-8", "replace").decode("utf-8", "replace"), flush=True)
    if _LOG_FP:
        _LOG_FP.write(msg + "\n")
        _LOG_FP.flush()


def ok(msg: str) -> None:
    log(f"  [ OK ] {msg}")


def warn(msg: str) -> None:
    log(f"  [WARN] {msg}")


def bad(msg: str) -> None:
    log(f"  [FAIL] {msg}")


def info(msg: str) -> None:
    log(f"         {msg}")


def _disp_width(text: str) -> int:
    """按终端显示宽度计数：中日韩全角字符算 2 列。"""
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def _pad(text: str, width: int, align: str = "left") -> str:
    """按显示宽度补齐，避免中英混排时表格错位。"""
    gap = max(0, width - _disp_width(text))
    return text + " " * gap if align == "left" else " " * gap + text


# ---------------------------------------------------------------- Win32 绑定
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
ULONG_PTR = ctypes.c_size_t

# 需要跳过的“我们自己的/无意义的”窗口类
SKIP_CLASSES = {
    "ConsoleWindowClass",
    "CASCADIA_HOSTING_WINDOW_CLASS",
    "ApplicationFrameWindow",
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "IME",
    "MSCTFIME UI",
}


def _bind_win32() -> None:
    """显式声明参数/返回值类型，避免 64 位下句柄被截断成 int32。"""
    user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
    user32.EnumWindows.restype = wt.BOOL
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.IsWindowVisible.restype = wt.BOOL
    user32.IsWindow.argtypes = [wt.HWND]
    user32.IsWindow.restype = wt.BOOL
    user32.IsIconic.argtypes = [wt.HWND]
    user32.IsIconic.restype = wt.BOOL
    user32.GetWindowTextLengthW.argtypes = [wt.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user32.GetClientRect.restype = wt.BOOL
    user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    user32.GetWindowRect.restype = wt.BOOL
    user32.ClientToScreen.argtypes = [wt.HWND, ctypes.POINTER(wt.POINT)]
    user32.ClientToScreen.restype = wt.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.GetForegroundWindow.restype = wt.HWND
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.SetForegroundWindow.restype = wt.BOOL
    user32.BringWindowToTop.argtypes = [wt.HWND]
    user32.BringWindowToTop.restype = wt.BOOL
    user32.SetFocus.argtypes = [wt.HWND]
    user32.SetFocus.restype = wt.HWND
    user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wt.BOOL
    user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
    user32.AttachThreadInput.restype = wt.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    user32.GetWindowThreadProcessId.restype = wt.DWORD
    user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
    user32.SetCursorPos.restype = wt.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
    user32.GetCursorPos.restype = wt.BOOL
    user32.GetWindowDC.argtypes = [wt.HWND]
    user32.GetWindowDC.restype = wt.HDC
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    user32.PrintWindow.restype = wt.BOOL
    user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = wt.UINT

    kernel32.GetCurrentThreadId.restype = wt.DWORD
    kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    kernel32.OpenProcess.restype = wt.HANDLE
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
    ]
    kernel32.QueryFullProcessImageNameW.restype = wt.BOOL

    advapi32.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
    advapi32.OpenProcessToken.restype = wt.BOOL
    advapi32.GetTokenInformation.argtypes = [
        wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)
    ]
    advapi32.GetTokenInformation.restype = wt.BOOL

    gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
    gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
    gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
    gdi32.SelectObject.argtypes = [wt.HDC, ctypes.c_void_p]
    gdi32.SelectObject.restype = ctypes.c_void_p
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    gdi32.GetDIBits.argtypes = [
        wt.HDC, ctypes.c_void_p, wt.UINT, wt.UINT,
        ctypes.c_void_p, ctypes.c_void_p, wt.UINT,
    ]
    gdi32.GetDIBits.restype = ctypes.c_int


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wt.DWORD), ("wParamL", wt.WORD), ("wParamH", wt.WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


# SendInput 常量
INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000

# GetSystemMetrics 索引
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


# ---------------------------------------------------------------- DPI
def enable_dpi_awareness() -> str:
    """Per-Monitor v2 优先，退到 System DPI aware。必须在创建任何窗口/截图上下文之前调用。"""
    try:
        shcore = ctypes.WinDLL("shcore")
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.HRESULT
        hr = shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        if hr == 0:
            return "Per-Monitor v2 (shcore.SetProcessDpiAwareness)"
        # 0x80070005 = 已被程序清单/重复调用设置过，视为可用
        if hr == -2147024891:
            return "Per-Monitor v2 (已由程序清单设置)"
    except Exception:
        pass
    try:
        if ctypes.windll.user32.SetProcessDPIAware():
            return "System DPI aware (user32.SetProcessDPIAware)"
        return "DPI 感知设置未生效（可能已被清单固定），请留意坐标是否偏移"
    except Exception as exc:  # pragma: no cover
        return f"设置失败: {exc}"


# ---------------------------------------------------------------- 窗口发现
def get_title(hwnd: int) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def get_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def get_client_box(hwnd: int):
    """返回客户区在屏幕坐标系下的 (left, top, width, height)。"""
    rect = wt.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    width = rect.right - rect.left
    height = rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    origin = wt.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None
    return origin.x, origin.y, width, height


def enum_windows():
    """枚举所有可见顶层窗口，返回结构化列表（已剔除本进程自己的窗口）。"""
    results = []
    self_pid = os.getpid()

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        title = get_title(hwnd)
        if not title:
            return True
        cls = get_class(hwnd)
        if cls in SKIP_CLASSES:
            return True
        # 本进程的窗口不参与匹配：GUI 标题可能也带游戏关键字，会把自己抓进去。
        p = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p))
        if p.value == self_pid:
            return True
        minimized = bool(user32.IsIconic(hwnd))
        box = get_client_box(hwnd)
        if not box:
            # 最小化窗口的客户区是 0x0，GetClientRect 拿不到尺寸；
            # 这里必须保留该窗口，否则 force_foreground() 的还原逻辑永远没机会执行。
            if not minimized:
                return True
            box = (0, 0, 0, 0)
        left, top, width, height = box
        if not minimized and (width < 200 or height < 150):  # 过滤工具条/气泡等小窗
            return True
        # 最小化时用窗口矩形估算面积，供“择优取最大”排序使用
        area = width * height
        if minimized:
            wrect = wt.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
                area = max(0, wrect.right - wrect.left) * max(0, wrect.bottom - wrect.top)
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        results.append(
            {
                "hwnd": int(hwnd) if hwnd else 0,
                "title": title,
                "cls": cls,
                "pid": pid.value,
                "box": (left, top, width, height),
                "area": area,
                "minimized": minimized,
            }
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    results.sort(key=lambda item: item["area"], reverse=True)
    return results


def find_game_window(keywords, prefer_largest: bool = True,
                     exclude_keywords=None, exe_names=None):
    """按标题关键字匹配候选窗口（不区分大小写）。

    exclude_keywords 命中的标题直接跳过（默认 爬塔/控制台，排除本程序界面）；
    exe_names 命中的进程优先（如 onmyoji.exe），进程名读不到时退回纯标题匹配。
    """
    lowered = [k.lower() for k in keywords if k]
    excluded = [k.lower() for k in (exclude_keywords or []) if k]
    exes = [n.lower() for n in (exe_names or []) if n]
    pool = [
        w for w in enum_windows()
        if not any(k in w["title"].lower() for k in excluded)
    ]
    if exes:
        by_exe = [w for w in pool if process_basename(w["pid"]) in exes]
        candidates = by_exe or [
            w for w in pool if any(k in w["title"].lower() for k in lowered)
        ]
    else:
        candidates = [w for w in pool if any(k in w["title"].lower() for k in lowered)]
    if not candidates:
        return None, []
    if prefer_largest:
        candidates.sort(key=lambda item: item["area"], reverse=True)
    return candidates[0], candidates


# ---------------------------------------------------------------- 进程信息
def get_process_path(pid: int) -> str:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        kernel32.CloseHandle(handle)
    return ""


def process_basename(pid: int) -> str:
    """进程可执行文件名（小写），取不到返回空串。"""
    path = get_process_path(pid)
    return os.path.basename(path).lower() if path else ""


def is_process_elevated(pid: int):
    """返回 True/False；查询失败返回 None（通常是权限不足，此时无法判断）。"""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    TOKEN_QUERY = 0x0008
    TOKEN_ELEVATION = 20
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    token = wt.HANDLE()
    try:
        if not advapi32.OpenProcessToken(handle, TOKEN_QUERY, ctypes.byref(token)):
            return None
        elevated = wt.DWORD(0)
        returned = wt.DWORD(0)
        if not advapi32.GetTokenInformation(
            token, TOKEN_ELEVATION, ctypes.byref(elevated),
            ctypes.sizeof(elevated), ctypes.byref(returned)
        ):
            return None
        return bool(elevated.value)
    finally:
        if token.value:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(handle)


def is_self_elevated() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ---------------------------------------------------------------- 窗口置前
def force_foreground(hwnd: int) -> bool:
    """最小化则还原，并尝试把窗口提到前台（绕过前台锁）。

    返回 False 的两种真实情况都要能被调用方看出来：
      a) 还原被 UIPI 拦掉（游戏管理员运行、本程序不是，ShowWindow 静默失败）；
      b) 前台锁没撬开。
    最小化窗口即使“是前台窗口”，也不能算还原成功——所以最后要同时校验 IsIconic。
    """
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        for _ in range(8):          # 还原动画/跨线程过程需要时间
            time.sleep(0.15)
            if not user32.IsIconic(hwnd):
                break
        if user32.IsIconic(hwnd):
            return False            # 多半是权限不一致，交给调用方明确提示
    if user32.GetForegroundWindow() == hwnd:
        return True

    cur_tid = kernel32.GetCurrentThreadId()
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)

    attached = []
    for tid in (fg_tid, tgt_tid):
        if tid and tid != cur_tid:
            if user32.AttachThreadInput(cur_tid, tid, True):
                attached.append(tid)
    try:
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
        user32.SetFocus(hwnd)
    finally:
        for tid in attached:
            user32.AttachThreadInput(cur_tid, tid, False)

    time.sleep(0.35)
    return user32.GetForegroundWindow() == hwnd and not user32.IsIconic(hwnd)


# ---------------------------------------------------------------- 截图
def capture_mss(box):
    left, top, width, height = box
    factory = getattr(mss, "MSS", None) or mss.mss  # 兼容新旧版本
    with factory() as sct:
        shot = sct.grab(
            {"left": int(left), "top": int(top), "width": int(width), "height": int(height)}
        )
        frame = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
    return frame[:, :, :3].copy()  # BGRA -> BGR


def capture_printwindow(hwnd: int, width: int, height: int):
    """抓窗口自身内容（含被遮挡/部分硬件加速场景），返回 BGR。"""
    hdc = user32.GetWindowDC(hwnd)
    if not hdc:
        raise OSError("GetWindowDC 失败")
    mem_dc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, width, height)
    old = gdi32.SelectObject(mem_dc, bmp)
    try:
        PW_RENDERFULLCONTENT = 0x00000002
        if not user32.PrintWindow(hwnd, mem_dc, PW_RENDERFULLCONTENT):
            if not user32.PrintWindow(hwnd, mem_dc, 0):
                raise OSError("PrintWindow 返回 0（窗口可能禁止抓取）")

        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = width
        bi.bmiHeader.biHeight = -height  # 负值 = top-down
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0  # BI_RGB

        buf = (ctypes.c_ubyte * (width * height * 4))()
        lines = gdi32.GetDIBits(
            mem_dc, bmp, 0, height, buf, ctypes.byref(bi), 0
        )
        if not lines:
            raise OSError("GetDIBits 失败")
        frame = np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 4)
        return frame[:, :, :3].copy()
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hdc)


def frame_stats(frame):
    """亮度均值/标准差，用来判断黑屏或纯色（硬件加速抓不到的典型表现）。"""
    if frame is None or np is None:
        return None
    gray = frame.astype(np.float32).mean(axis=2)
    return {"mean": float(gray.mean()), "std": float(gray.std())}


def diff_ratio(a, b):
    """两帧差异像素占比（每通道差 >12 视为变化）。"""
    if a is None or b is None or np is None:
        return None
    h = min(a.shape[0], b.shape[0])
    w = min(a.shape[1], b.shape[1])
    if h <= 0 or w <= 0:
        return None
    da = a[:h, :w].astype(np.int16)
    db = b[:h, :w].astype(np.int16)
    delta = np.abs(da - db).max(axis=2)
    return float((delta > 12).mean())


def save_png(path: Path, frame) -> bool:
    """零依赖 PNG 写出（不引入 PIL/cv2）。"""
    if frame is None or np is None:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    height, width = frame.shape[:2]
    rgb = frame[:, :, ::-1]  # BGR -> RGB
    raw = b"".join(b"\x00" + rgb[row].tobytes() for row in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
    return True


def prune_captures(folder: Path, keep: int) -> None:
    if keep <= 0 or not folder.is_dir():
        return
    files = sorted(folder.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- 输入
def _to_absolute(screen_x: int, screen_y: int):
    """屏幕坐标 -> SendInput 绝对坐标（0~65535，映射到整个虚拟桌面）。"""
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(user32.GetSystemMetrics(SM_CXVIRTUALSCREEN), 2)
    vh = max(user32.GetSystemMetrics(SM_CYVIRTUALSCREEN), 2)
    nx = int(round((screen_x - vx) * 65535 / (vw - 1)))
    ny = int(round((screen_y - vy) * 65535 / (vh - 1)))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def _send_mouse(flags: int, x: int = 0, y: int = 0) -> None:
    payload = INPUT(
        type=INPUT_MOUSE,
        u=_INPUTUNION(
            mi=MOUSEINPUT(dx=x, dy=y, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
        ),
    )
    sent = user32.SendInput(1, ctypes.byref(payload), ctypes.sizeof(INPUT))
    if sent != 1:
        raise OSError(f"SendInput 失败 (GetLastError={ctypes.get_last_error()})")


def click_at(screen_x: int, screen_y: int) -> None:
    """移动 -> 短暂停顿 -> 按下 -> 抬起。走 SendInput，兼容大多数 DirectInput 游戏。"""
    abs_x, abs_y = _to_absolute(screen_x, screen_y)
    user32.SetCursorPos(int(screen_x), int(screen_y))
    _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, abs_x, abs_y)
    time.sleep(random.uniform(0.03, 0.09))
    _send_mouse(MOUSEEVENTF_LEFTDOWN)
    time.sleep(random.uniform(0.05, 0.12))
    _send_mouse(MOUSEEVENTF_LEFTUP)


def resolve_point(spec, width: int, height: int, jitter: int):
    """把配置里的 test_point 解析成客户区相对像素坐标，并加随机偏移。"""
    if isinstance(spec, str) and spec.strip().lower() == "center":
        x, y = width // 2, height // 2
    elif isinstance(spec, (list, tuple)) and len(spec) == 2:
        try:
            x, y = int(float(spec[0])), int(float(spec[1]))
        except (TypeError, ValueError):
            x, y = width // 2, height // 2
    else:
        x, y = width // 2, height // 2

    if jitter > 0:
        x += random.randint(-jitter, jitter)
        y += random.randint(-jitter, jitter)
    x = max(1, min(width - 2, x))
    y = max(1, min(height - 2, y))
    return x, y


# ---------------------------------------------------------------- 配置
DEFAULT_CONFIG = {
    "window": {"title_keywords": ["阴阳师", "Onmyoji"], "prefer_largest": True},
    "capture": {"backend": "mss", "auto_fallback": True, "save_dir": "captures", "keep_last": 50},
    "click": {
        "test_point": "center",
        "jitter_px": 6,
        "delay_range": [0.30, 0.80],
        "verify_diff_ratio": 0.0015,
        "settle_ms": 450,
    },
    "safe_click_zone": {"x": 0.32, "y": 0.78, "w": 0.36, "h": 0.14},
}


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: Path) -> dict:
    if yaml is None:
        warn("未安装 PyYAML，使用内置默认配置（建议执行 pip install -r requirements.txt）")
        return DEFAULT_CONFIG
    if not path.is_file():
        warn(f"找不到配置文件 {path}，使用内置默认配置")
        return DEFAULT_CONFIG
    try:
        with path.open("r", encoding="utf-8") as fp:
            data = yaml.safe_load(fp) or {}
        return _merge(DEFAULT_CONFIG, data)
    except Exception as exc:
        warn(f"配置文件解析失败（{exc}），使用内置默认配置")
        return DEFAULT_CONFIG


# ---------------------------------------------------------------- 主流程
def print_window_list() -> None:
    log("当前可见窗口（按客户区面积降序，取前 30 个）：")
    log("")
    log(f"  {_pad('HWND', 10, 'right')}  {_pad('PID', 6, 'right')}  "
        f"{_pad('客户区', 12, 'right')}  {_pad('类名', 28)} 标题")
    log("  " + "-" * 96)
    for win in enum_windows()[:30]:
        left, top, width, height = win["box"]
        flag = " [最小化]" if win["minimized"] else ""
        log(
            f"  {win['hwnd']:>10}  {win['pid']:>6}  "
            f"{_pad(f'{width}x{height}', 12, 'right')}  "
            f"{_pad(win['cls'][:28], 28)} {win['title'][:46]}{flag}"
        )
    log("")
    log("把游戏标题里的关键字填进 config.yaml 的 window.title_keywords 即可。")


def main() -> int:
    global _LOG_FP

    parser = argparse.ArgumentParser(
        description="阴阳师 PC 端自动化 · 第 1 步环境自检",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python test_pc_env.py --list\n"
            "  python test_pc_env.py --dry-run\n"
            "  python test_pc_env.py --click 960,540\n"
        ),
    )
    parser.add_argument("--config", default=str(HERE / "config.yaml"), help="配置文件路径")
    parser.add_argument("--list", action="store_true", help="只列出可见窗口，帮助确认标题关键字")
    parser.add_argument("--dry-run", action="store_true", help="只截图与检查，不发送点击")
    parser.add_argument("--click", default=None, help="自定义测试点击点，格式 x,y（客户区相对像素）")
    parser.add_argument("--save", default=None, help="截图保存目录（覆盖配置）")
    parser.add_argument("--no-log", action="store_true", help="不写日志文件")
    args = parser.parse_args()

    start = datetime.now()
    log_dir = HERE / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    if not args.no_log:
        _LOG_FP = (log_dir / f"test_pc_env_{start:%Y%m%d_%H%M%S}.log").open(
            "w", encoding="utf-8"
        )

    log("=" * 78)
    log("  阴阳师 PC 桌面端自动化 · 第 1 步 环境自检")
    log(f"  {start:%Y-%m-%d %H:%M:%S}    Python {sys.version.split()[0]}    平台 {sys.platform}")
    log("=" * 78)

    if not IS_WIN:
        bad("本脚本只能在 Windows 上运行（当前平台不是 win32）")
        return 2

    _bind_win32()
    dpi_mode = enable_dpi_awareness()   # 必须早于任何枚举/截图，--list 也要一致
    cfg = load_config(Path(args.config).expanduser())

    if args.list:
        print_window_list()
        return 0

    if np is None:
        bad("缺少 numpy，请先执行: python -m pip install -r requirements.txt")
        return 2

    hazards = 0   # 警告数
    fatals = 0    # 致命错误数
    click_state = "SKIP"

    # --- 1. DPI ---------------------------------------------------------
    log("")
    log("[1/6] 进程 DPI 感知")
    ok(dpi_mode)
    info(f"系统缩放影响：垂直 {user32.GetSystemMetrics(4)}px / 水平 {user32.GetSystemMetrics(5)}px")
    log("")

    # --- 2. 找窗口 ------------------------------------------------------
    log("[2/6] 查找游戏窗口")
    keywords = cfg["window"].get("title_keywords") or ["阴阳师"]
    info(f"标题关键字：{keywords}")
    win, candidates = find_game_window(
        keywords,
        cfg["window"].get("prefer_largest", True),
        exclude_keywords=cfg["window"].get("exclude_keywords"),
        exe_names=cfg["window"].get("exe_names"),
    )
    if win is None:
        bad(f"没有找到标题包含 {keywords} 的可见窗口")
        log("")
        info("排查顺序：")
        info("  1) 游戏是否已启动并显示在主桌面（不是最小化到托盘）")
        info("  2) 跑 `python test_pc_env.py --list` 看真实窗口标题，再改 config.yaml")
        info("  3) 若游戏以管理员身份运行，本脚本也必须用管理员终端启动，否则枚举不到部分窗口")
        log("")
        fatals += 1
        print_window_list()
        return 2

    left, top, width, height = win["box"]
    exe = get_process_path(win["pid"])
    ok(f"命中窗口：{win['title']}")
    info(f"HWND={win['hwnd']}  PID={win['pid']}  类名={win['cls']}")
    info(f"进程路径：{exe or '(查询不到，可能需要管理员权限)'}")
    if win["minimized"]:
        info("客户区：窗口当前最小化，尺寸待还原后重新读取")
    else:
        info(f"客户区：{width}x{height}  屏幕原点=({left}, {top})")
    if len(candidates) > 1:
        warn(f"共 {len(candidates)} 个候选窗口，已按客户区面积选最大；其余：")
        for extra in candidates[1:4]:
            info(f"  - {extra['title']}  ({extra['box'][2]}x{extra['box'][3]})")
        hazards += 1
    if not win["minimized"] and (width < 800 or height < 600):
        warn(f"客户区偏小（{width}x{height}），建议游戏窗口至少 1024x576，图标识别会更稳")
        hazards += 1
    log("")

    # --- 3. 状态与权限 --------------------------------------------------
    log("[3/6] 窗口状态与权限检查")
    if win["minimized"]:
        warn("窗口处于最小化，立即尝试还原")
        hazards += 1
    fg_ok = force_foreground(win["hwnd"])
    if fg_ok:
        ok("窗口已在前台（截屏内容是游戏画面）")
    else:
        bad("无法把游戏窗口提到前台，截屏可能抓到别的程序")
        info("常见原因：游戏以管理员运行 / 前台窗口锁 / 另一个置顶窗口遮挡")
        fatals += 1

    # 客户区原点复核：置于前台后可能因 DPI/边框变化而移动；最小化窗口在还原后才能读到尺寸
    box = get_client_box(win["hwnd"])
    for _ in range(10):          # 还原后客户区可能还没算好，轮询几次再判死
        if box is not None:
            break
        time.sleep(0.2)
        box = get_client_box(win["hwnd"])
    if box is None:
        if user32.IsIconic(win["hwnd"]):
            bad("窗口仍处于最小化，客户区尺寸为 0")
            if is_process_elevated(win["pid"]) and not is_self_elevated():
                info("游戏以管理员权限运行、本程序不是：Windows（UIPI）会拦截窗口还原。")
                info("请用「以管理员身份」重开终端，或手动把游戏窗口还原后再跑本脚本。")
        else:
            bad("还原后仍取不到客户区尺寸，无法继续（窗口可能被隐藏或正在销毁）")
        fatals += 1
        return 2
    if box != (left, top, width, height):
        info(f"客户区位置已刷新：{box[2]}x{box[3]} @ ({box[0]}, {box[1]})")
        left, top, width, height = box
    if width < 800 or height < 600:
        warn(f"客户区偏小（{width}x{height}），建议游戏窗口至少 1024x576，图标识别会更稳")
        hazards += 1
    win["box"] = (left, top, width, height)

    game_elev = is_process_elevated(win["pid"])
    self_elev = is_self_elevated()
    if game_elev is None:
        warn("读不到游戏进程的提权状态（通常是权限不足）——若点击无反应，请用管理员终端重跑")
        hazards += 1
    elif game_elev and not self_elev:
        bad("游戏以管理员权限运行，而本脚本不是 → 系统会拦截模拟点击（UIPI）")
        info("解决：右键终端 / VS Code → 以管理员身份运行，再执行本脚本")
        fatals += 1
    elif game_elev and self_elev:
        ok("游戏与本脚本同为管理员权限，点击不会被拦截")
    else:
        ok(f"权限一致（脚本{ '管理员' if self_elev else '普通' } / 游戏{ '管理员' if game_elev else '普通' }）")
    log("")

    # --- 4. 截图 --------------------------------------------------------
    log("[4/6] 客户区截图")
    backend = cfg["capture"].get("backend", "mss")
    if mss is None and str(backend).lower() == "mss":
        warn("未安装 mss，退回 PrintWindow 截图")
        backend = "printwindow"
    save_dir = Path(args.save) if args.save else (HERE / cfg["capture"].get("save_dir", "captures"))
    save_dir.mkdir(parents=True, exist_ok=True)

    frame = None
    used = None
    if str(backend).lower() == "printwindow":
        try:
            frame = capture_printwindow(win["hwnd"], width, height)
            used = "PrintWindow"
        except OSError as exc:
            bad(f"PrintWindow 截图失败：{exc}")
    else:
        try:
            frame = capture_mss((left, top, width, height))
            used = "mss"
        except Exception as exc:
            bad(f"mss 截图失败：{exc}")

    stats = frame_stats(frame)
    if frame is None:
        fatals += 1
        bad("截图完全失败，无法继续")
        return 2

    ok(f"{used} 截图成功：{frame.shape[1]}x{frame.shape[0]}  均值={stats['mean']:.1f} 标准差={stats['std']:.1f}")
    if stats["std"] < 1.5:
        warn("画面几乎是纯色，疑似黑屏/抓不到渲染内容")
        hazards += 1
        if cfg["capture"].get("auto_fallback", True) and used == "mss":
            info("尝试 PrintWindow 兜底对比 …")
            try:
                alt = capture_printwindow(win["hwnd"], width, height)
                alt_stats = frame_stats(alt)
                if alt is not None and alt_stats and alt_stats["std"] >= 1.5:
                    ok(f"PrintWindow 有效（标准差 {alt_stats['std']:.1f}），建议把 capture.backend 改为 printwindow")
                    frame = alt
                    used = "PrintWindow"
                else:
                    warn("PrintWindow 同样是纯色：游戏可能处于独占全屏或使用了硬件加速浮层")
                    info("处理：游戏内切到“窗口化 / 无边框窗口”模式后重试；仍失败则第 2 步改用 dxcam/Windows Graphics Capture")
            except OSError as exc:
                warn(f"PrintWindow 兜底失败：{exc}")

    stamp = datetime.now().strftime("%H%M%S")
    shot_path = save_dir / f"client_{stamp}.png"
    if save_png(shot_path, frame):
        ok(f"截图已保存：{shot_path}")
    else:
        warn("截图保存失败")
        hazards += 1
    prune_captures(save_dir, int(cfg["capture"].get("keep_last", 50)))
    log("")

    # --- 5. 点击连通性 --------------------------------------------------
    log("[5/6] 点击连通性测试")
    click_cfg = cfg["click"]
    if args.dry_run:
        warn("--dry-run：跳过真实点击，仅验证截图链路")
    else:
        if args.click:
            try:
                px, py = [int(v) for v in args.click.split(",")]
                point_spec = [px, py]
            except ValueError:
                bad(f"--click 参数格式错误：{args.click}（应为 x,y）")
                return 2
        else:
            point_spec = click_cfg.get("test_point", "center")

        jitter = int(click_cfg.get("jitter_px", 6))
        rx, ry = resolve_point(point_spec, width, height, jitter)
        delay_lo, delay_hi = (click_cfg.get("delay_range") or [0.3, 0.8])[:2]
        settle = int(click_cfg.get("settle_ms", 450)) / 1000.0
        threshold = float(click_cfg.get("verify_diff_ratio", 0.0015))

        info(f"目标点（客户区相对）：({rx}, {ry})  → 屏幕 ({left + rx}, {top + ry})")
        pause = random.uniform(float(delay_lo), float(delay_hi))
        info(f"随机延迟 {pause:.2f}s 后点击 …")
        time.sleep(pause)

        before = capture_mss((left, top, width, height)) if used == "mss" else frame
        try:
            click_at(left + rx, top + ry)
        except OSError as exc:
            bad(f"发送点击失败：{exc}")
            fatals += 1
            click_state = "FAIL"
        else:
            cursor = wt.POINT()
            user32.GetCursorPos(ctypes.byref(cursor))
            if (cursor.x, cursor.y) == (left + rx, top + ry):
                ok(f"鼠标已到达目标点 ({cursor.x}, {cursor.y})")
            else:
                warn(f"鼠标落在 ({cursor.x}, {cursor.y})，与目标 ({left + rx}, {top + ry}) 不一致")
                hazards += 1
                click_state = "WARN"

            time.sleep(settle)
            after = (
                capture_mss((left, top, width, height))
                if used == "mss"
                else capture_printwindow(win["hwnd"], width, height)
            )
            ratio = diff_ratio(before, after)
            if ratio is None:
                warn("无法计算帧差异（截图后端不支持前后对比）")
                hazards += 1
                click_state = "WARN"
            elif ratio >= threshold:
                ok(f"画面变化 {ratio * 100:.2f}% ≥ 阈值 {threshold * 100:.2f}% → 点击已生效")
                click_state = "OK"
            else:
                warn(f"画面变化仅 {ratio * 100:.3f}% → 无法确认点击生效")
                info("可能原因：")
                info("  a) 点在了无响应区域（换 --click x,y 指到按钮上再试）")
                info("  b) 游戏用管理员权限运行，脚本权限不足（见 [3/6] 结论）")
                info("  c) 游戏以独占全屏运行，窗口未真正获得输入焦点")
                hazards += 1
                click_state = "WARN"

            diff_path = save_dir / f"after_click_{datetime.now():%H%M%S}.png"
            save_png(diff_path, after)
            info(f"点击后画面已保存：{diff_path}")
    log("")

    # --- 6. 结论 --------------------------------------------------------
    log("[6/6] 自检结论")
    log("  " + "-" * 74)
    checks = [
        ("DPI 感知", "OK" if "失败" not in dpi_mode else "FAIL"),
        ("窗口定位", "OK"),
        ("客户区坐标", f"OK ({width}x{height})"),
        ("前台/遮挡", "OK" if fg_ok else "FAIL"),
        ("权限一致性", "FAIL" if (game_elev and not self_elev) else "OK"),
        ("截图非黑屏", "OK" if stats["std"] >= 1.5 else "WARN"),
        ("点击生效", click_state),
    ]
    for name, state in checks:
        log(f"  {_pad(name, 16)} {state}")

    log("  " + "-" * 74)
    if fatals:
        bad(f"存在 {fatals} 个致命问题，请先修掉再进入第 2 步")
        return 2
    if hazards:
        warn(f"自检通过，但有 {hazards} 处需要确认（见上方 WARN）")
        info("若点击 WARN 已确认是“点在无响应区域”，可忽略")
        return 1

    log("")
    log("全部通过 —— 环境可支撑第 2 步（模板匹配 + 状态机）。")
    info(f"本次截图：{shot_path}")
    info("下一步建议：把游戏停在挑战准备界面，截几张图放进 assets/，开始做模板匹配。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("")
        log("已手动中断。")
        sys.exit(130)
    finally:
        if _LOG_FP:
            _LOG_FP.close()
