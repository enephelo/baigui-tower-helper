# -*- coding: utf-8 -*-
"""窗口 / 截图 / 输入 封装（Win32 + mss + SendInput）。

只做三件事：
  1. 按标题找到游戏窗口，管理「客户区」在屏幕上的位置（窗口移动、缩放、还原都能自愈）
  2. 截取客户区画面（mss 为主，PrintWindow 兜底）
  3. 把「客户区相对坐标」换算成屏幕坐标后用 SendInput 点击

不读写游戏内存，不拦截封包，只做图像识别 + 系统级模拟输入。
"""

from __future__ import annotations

import ctypes
import os
import random
import struct
import time
import zlib
from ctypes import wintypes as wt
from dataclasses import dataclass
from pathlib import Path

import numpy as np

try:
    import mss
except ImportError:  # pragma: no cover
    mss = None

# ----------------------------------------------------------------- Win32 绑定
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
ULONG_PTR = ctypes.c_size_t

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


INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_ABSOLUTE = 0x8000

SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN = 76, 77
SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 78, 79


def _bind() -> None:
    user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
    user32.EnumWindows.restype = wt.BOOL
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.IsWindowVisible.restype = wt.BOOL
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
        wt.HDC, ctypes.c_void_p, wt.UINT, wt.UINT, ctypes.c_void_p, ctypes.c_void_p, wt.UINT
    ]
    gdi32.GetDIBits.restype = ctypes.c_int


_bind()


class WindowLostError(RuntimeError):
    """窗口消失 / 最小化 / 取不到客户区 —— 调用方应暂停并提示人工处理。"""


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    cls: str
    pid: int
    box: tuple[int, int, int, int]   # 客户区 left, top, width, height
    minimized: bool
    area: int = 0


def enable_dpi_awareness() -> str:
    """必须在枚举窗口 / 截图之前调用，否则高缩放下坐标全错。"""
    try:
        shcore = ctypes.WinDLL("shcore")
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.HRESULT
        hr = shcore.SetProcessDpiAwareness(2)
        if hr == 0:
            return "Per-Monitor v2"
        if hr == -2147024891:
            return "Per-Monitor v2（已由程序清单设置）"
    except Exception:
        pass
    try:
        if ctypes.windll.user32.SetProcessDPIAware():
            return "System DPI aware"
    except Exception:
        pass
    return "DPI 感知设置失败，坐标可能偏移"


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
    """客户区在屏幕坐标系下的 (left, top, width, height)；最小化或隐藏时返回 None。"""
    rect = wt.RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        return None
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    origin = wt.POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        return None
    return origin.x, origin.y, width, height


def enum_windows() -> list[WindowInfo]:
    """枚举可见顶层窗口。

    注意：最小化窗口的 GetClientRect 是 0x0，这里**必须保留**这类窗口（只把尺寸记为 0），
    否则“最小化 -> 还原”的自动恢复逻辑根本没机会执行。
    """
    out: list[WindowInfo] = []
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

        # 排除本进程自己的窗口：GUI 标题里也常带游戏关键字（如都含“阴阳师”），
        # 不过滤就会把自己当成游戏窗口抓进去，截图/点击全打在界面上。
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == self_pid:
            return True

        minimized = bool(user32.IsIconic(hwnd))
        box = get_client_box(hwnd)
        if box is None:
            if not minimized:
                return True
            box = (0, 0, 0, 0)  # 占位，还原后再取
        width, height = box[2], box[3]
        if not minimized and (width < 200 or height < 150):
            return True

        area = width * height
        if minimized:
            wrect = wt.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
                area = max(0, wrect.right - wrect.left) * max(0, wrect.bottom - wrect.top)

        out.append(
            WindowInfo(
                hwnd=int(hwnd) if hwnd else 0,
                title=title,
                cls=cls,
                pid=pid.value,
                box=box,
                minimized=minimized,
                area=area,
            )
        )
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    out.sort(key=lambda w: w.area, reverse=True)
    return out


def process_name(pid: int) -> str:
    """进程可执行文件名（小写），例如 onmyoji.exe；取不到返回空串。"""
    path = get_process_path(pid)
    return os.path.basename(path).lower() if path else ""


def find_window(
    keywords: list[str],
    prefer_largest: bool = True,
    exclude_keywords: list[str] | None = None,
    exe_names: list[str] | None = None,
):
    """找游戏窗口；返回 (最佳窗口, 全部候选)。

    三层过滤，专治「标题撞车」（例如 GUI 标题 `百鬼爬塔助手 · 控制台` 与游戏标题
    `阴阳师-MuMu模拟器专版` 都含“阴阳师”，旧逻辑会把界面自己当成游戏抓走）：

      1. 本进程的窗口在 enum_windows() 里已剔除；
      2. `exclude_keywords`：标题含这些词的一律不候选（默认 爬塔 / 控制台）；
      3. `exe_names`：命中进程名的候选优先——标题可以改，进程名更可靠。
         进程名读不到时（权限不足）自动退回纯标题匹配，不会因此找不到窗口。
    """
    lowered = [k.lower() for k in (keywords or []) if k]
    excluded = [k.lower() for k in (exclude_keywords or []) if k]
    exes = [n.lower() for n in (exe_names or []) if n]

    def _excluded(win: WindowInfo) -> bool:
        title = win.title.lower()
        return any(k in title for k in excluded)

    pool = [w for w in enum_windows() if not _excluded(w)]

    if exes:
        by_exe = [w for w in pool if process_name(w.pid) in exes]
        if by_exe:
            candidates = by_exe
        else:
            candidates = [w for w in pool if any(k in w.title.lower() for k in lowered)]
    else:
        candidates = [w for w in pool if any(k in w.title.lower() for k in lowered)]

    if not candidates:
        return None, []
    if prefer_largest:
        candidates.sort(key=lambda w: w.area, reverse=True)
    return candidates[0], candidates


def get_process_path(pid: int) -> str:
    handle = kernel32.OpenProcess(0x1000, False, pid)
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


def is_process_elevated(pid: int):
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    token = wt.HANDLE()
    try:
        if not advapi32.OpenProcessToken(handle, 0x0008, ctypes.byref(token)):
            return None
        elevated = wt.DWORD(0)
        returned = wt.DWORD(0)
        if not advapi32.GetTokenInformation(
            token, 20, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(returned)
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


def force_foreground(hwnd: int) -> bool:
    """还原最小化 + 置前。返回是否「既已还原又在前台」。

    注意：跨权限（游戏管理员 / 本程序普通）时，ShowWindow 会被 UIPI 静默拦掉，
    窗口看起来“还原失败”。这里会轮询确认，别把假成功当成真成功。
    """
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        for _ in range(8):          # 还原动画/跨线程过程需要时间
            time.sleep(0.15)
            if not user32.IsIconic(hwnd):
                break
        if user32.IsIconic(hwnd):
            return False            # 多半是权限不一致，调用方要给出明确提示
    if user32.GetForegroundWindow() == hwnd:
        return True

    cur_tid = kernel32.GetCurrentThreadId()
    fg = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)

    attached = []
    for tid in (fg_tid, tgt_tid):
        if tid and tid != cur_tid and user32.AttachThreadInput(cur_tid, tid, True):
            attached.append(tid)
    try:
        user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
        user32.SetFocus(hwnd)
    finally:
        for tid in attached:
            user32.AttachThreadInput(cur_tid, tid, False)
    time.sleep(0.3)
    return user32.GetForegroundWindow() == hwnd and not user32.IsIconic(hwnd)


# ----------------------------------------------------------------- 截图
def _mss_factory():
    return getattr(mss, "MSS", None) or mss.mss


def capture_printwindow(hwnd: int, width: int, height: int) -> np.ndarray:
    hdc = user32.GetWindowDC(hwnd)
    if not hdc:
        raise OSError("GetWindowDC 失败")
    mem_dc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, width, height)
    old = gdi32.SelectObject(mem_dc, bmp)
    try:
        if not user32.PrintWindow(hwnd, mem_dc, 0x00000002):  # PW_RENDERFULLCONTENT
            if not user32.PrintWindow(hwnd, mem_dc, 0):
                raise OSError("PrintWindow 返回 0")
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = width
        bi.bmiHeader.biHeight = -height
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        buf = (ctypes.c_ubyte * (width * height * 4))()
        if not gdi32.GetDIBits(mem_dc, bmp, 0, height, buf, ctypes.byref(bi), 0):
            raise OSError("GetDIBits 失败")
        frame = np.frombuffer(buf, dtype=np.uint8).reshape(height, width, 4)
        return frame[:, :, :3].copy()
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hdc)


def frame_std(frame: np.ndarray) -> float:
    """亮度标准差；接近 0 说明纯色/黑屏（硬件加速抓不到内容的典型表现）。"""
    return float(frame.astype(np.float32).mean(axis=2).std())


def diff_ratio(a: np.ndarray, b: np.ndarray) -> float:
    """两帧差异像素占比（任一通道差 >12 视为变化）。"""
    h = min(a.shape[0], b.shape[0])
    w = min(a.shape[1], b.shape[1])
    if h <= 0 or w <= 0:
        return 0.0
    da = a[:h, :w].astype(np.int16)
    db = b[:h, :w].astype(np.int16)
    return float((np.abs(da - db).max(axis=2) > 12).mean())


def save_png(path: Path, frame: np.ndarray) -> bool:
    """零依赖 PNG 写出（不引 PIL）。"""
    if frame is None:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    height, width = frame.shape[:2]
    rgb = frame[:, :, ::-1]
    raw = b"".join(b"\x00" + rgb[row].tobytes() for row in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )
    return True


def prune_dir(folder: Path, keep: int) -> None:
    if keep <= 0 or not folder.is_dir():
        return
    files = sorted(folder.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


# ----------------------------------------------------------------- 输入
def _to_absolute(screen_x: int, screen_y: int) -> tuple[int, int]:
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
    if user32.SendInput(1, ctypes.byref(payload), ctypes.sizeof(INPUT)) != 1:
        raise OSError(f"SendInput 失败 (GetLastError={ctypes.get_last_error()})")


def click_screen(screen_x: int, screen_y: int) -> None:
    abs_x, abs_y = _to_absolute(screen_x, screen_y)
    user32.SetCursorPos(int(screen_x), int(screen_y))
    _send_mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, abs_x, abs_y)
    time.sleep(random.uniform(0.03, 0.09))
    _send_mouse(MOUSEEVENTF_LEFTDOWN)
    time.sleep(random.uniform(0.05, 0.12))
    _send_mouse(MOUSEEVENTF_LEFTUP)


# ----------------------------------------------------------------- 会话
class GameWindow:
    """一个已附着到游戏窗口的会话：客户区坐标、截图、点击都从这里走。"""

    def __init__(self, cfg: dict, logger):
        self.cfg = cfg
        self.log = logger
        self.info: WindowInfo | None = None
        self.backend = str((cfg.get("capture") or {}).get("backend", "mss")).lower()
        self.auto_fallback = bool((cfg.get("capture") or {}).get("auto_fallback", True))
        # 截图目录必须是绝对路径：打包态相对路径会落到当前工作目录（可能是任意地方），
        # 统一按 app_root()（打包态=exe 目录，源码态=项目根）解析。
        raw_save_dir = (cfg.get("capture") or {}).get("save_dir", "captures")
        save_dir = Path(raw_save_dir)
        if not save_dir.is_absolute():
            from .paths import app_root

            save_dir = app_root() / save_dir
        self.save_dir = save_dir
        self.keep_last = int((cfg.get("capture") or {}).get("keep_last", 200))
        self._sct = None
        self._warned_black = False
        self._warned_elev = False

    # -- 附着 --------------------------------------------------------
    def attach(self) -> WindowInfo:
        win_cfg = self.cfg.get("window") or {}
        keywords = win_cfg.get("title_keywords") or ["阴阳师"]
        info, candidates = find_window(
            keywords,
            bool(win_cfg.get("prefer_largest", True)),
            exclude_keywords=win_cfg.get("exclude_keywords"),
            exe_names=win_cfg.get("exe_names"),
        )
        if info is None:
            raise WindowLostError(
                f"没有找到标题包含 {keywords} 的可见窗口。"
                "先跑 `python test_pc_env.py --list` 确认真实标题，再改 config.yaml。"
            )
        self.info = info
        self.log.info(
            "窗口: %s | HWND=%s PID=%s | 类名=%s",
            info.title, info.hwnd, info.pid, info.cls,
        )
        self.log.info("进程: %s", get_process_path(info.pid) or "(查不到)")
        if len(candidates) > 1:
            self.log.warning("命中 %d 个候选窗口，已取客户区最大的；其余：%s",
                             len(candidates), [c.title for c in candidates[1:4]])

        if info.minimized:
            self.log.warning("窗口处于最小化，正在还原 …")
        if not force_foreground(info.hwnd):
            self.log.warning("无法把游戏窗口提到前台：截屏可能抓到别的程序（若有置顶窗口请先关掉）")

        self._refresh_box()
        self._check_elevation()
        self._check_black_screen()
        return self.info

    def _check_elevation(self) -> None:
        game_elev = is_process_elevated(self.info.pid)
        self_elev = is_self_elevated()
        if game_elev is None:
            self.log.warning("读不到游戏进程的提权状态；若点击无效，请用管理员终端重跑")
        elif game_elev and not self_elev:
            self._warned_elev = True
            self.log.error(
                "游戏以管理员权限运行，本脚本不是 → Windows 会拦截模拟点击（UIPI）。"
                "请用管理员终端启动本脚本。"
            )
        else:
            self.log.info("权限一致（脚本%s / 游戏%s）",
                          "管理员" if self_elev else "普通", "管理员" if game_elev else "普通")

    def _check_black_screen(self) -> None:
        try:
            frame = self.capture()
        except Exception as exc:
            self.log.warning("首次截图失败：%s", exc)
            return
        std = frame_std(frame)
        if std < 1.5:
            self.log.warning("客户区截图几乎纯色（std=%.2f），疑似黑屏", std)
            self.log.warning("处理：游戏切到「窗口化 / 无边框窗口」；或把 capture.backend 改成 printwindow")

    # -- 客户区 ------------------------------------------------------
    def _refresh_box(self) -> tuple[int, int, int, int]:
        if self.info is None:
            raise WindowLostError("窗口未附着")
        if not user32.IsWindowVisible(self.info.hwnd):
            raise WindowLostError("游戏窗口已不可见（被关闭或隐藏）")
        box = get_client_box(self.info.hwnd)
        if box is None:
            minimized = bool(user32.IsIconic(self.info.hwnd))
            if minimized:
                restored = force_foreground(self.info.hwnd)
                for _ in range(10):      # 还原后客户区可能还没算好，轮询几次
                    box = get_client_box(self.info.hwnd)
                    if box is not None:
                        break
                    time.sleep(0.2)
                if box is None:
                    hint = (
                        "很可能是权限不一致：游戏以管理员运行，本程序不是 —— Windows（UIPI）"
                        "连还原窗口都会拦截。请以管理员身份重启本程序，或手动把游戏窗口还原后再试。"
                        if is_process_elevated(self.info.pid) and not is_self_elevated()
                        else "请手动还原游戏窗口后再试。"
                    )
                    raise WindowLostError(f"游戏窗口处于最小化且无法自动还原。{hint}")
            else:
                raise WindowLostError("取不到游戏客户区尺寸（窗口可能被隐藏、正在销毁，或尺寸为 0）")
        self.info.box = box
        return box

    @property
    def size(self) -> tuple[int, int]:
        box = self.info.box if self.info else (0, 0, 0, 0)
        return box[2], box[3]

    # -- 截图 --------------------------------------------------------
    def capture(self) -> np.ndarray:
        box = self._refresh_box()
        left, top, width, height = box
        if width < 2 or height < 2:
            raise WindowLostError(f"客户区尺寸异常：{width}x{height}")

        if self.backend == "printwindow":
            return capture_printwindow(self.info.hwnd, width, height)

        if mss is None:
            raise RuntimeError("缺少 mss 依赖，请执行: python -m pip install -r requirements.txt")
        if self._sct is None:
            self._sct = _mss_factory()()
        shot = self._sct.grab({"left": left, "top": top, "width": width, "height": height})
        frame = np.frombuffer(shot.bgra, dtype=np.uint8).reshape(shot.height, shot.width, 4)
        frame = frame[:, :, :3].copy()

        if self.auto_fallback and not self._warned_black and frame_std(frame) < 1.5:
            try:
                alt = capture_printwindow(self.info.hwnd, width, height)
                if frame_std(alt) >= 1.5:
                    self.log.warning("mss 抓到纯色，已自动切换到 PrintWindow 截图")
                    self.backend = "printwindow"
                    self._warned_black = True
                    return alt
            except OSError:
                pass
            self._warned_black = True
            self.log.warning("截图疑似黑屏：游戏可能独占全屏/硬件加速，建议切窗口化")
        return frame

    # -- 点击 --------------------------------------------------------
    def click_client(self, x: int, y: int, label: str = "") -> tuple[int, int]:
        """客户区相对坐标点击（带随机偏移 + 随机延迟）。返回实际点击的客户区坐标。"""
        box = self._refresh_box()
        click_cfg = self.cfg.get("click") or {}
        jitter = int(click_cfg.get("jitter_px", 6))
        width, height = box[2], box[3]
        if jitter > 0:
            x += random.randint(-jitter, jitter)
            y += random.randint(-jitter, jitter)
        x = max(1, min(width - 2, int(x)))
        y = max(1, min(height - 2, int(y)))

        lo, hi = (click_cfg.get("delay_range") or [0.25, 0.70])[:2]
        pause = random.uniform(float(lo), float(hi))
        if pause > 0:
            time.sleep(pause)

        click_screen(box[0] + x, box[1] + y)
        self.log.debug("点击%s 客户区 (%d, %d)，延迟 %.2fs",
                       f"「{label}」" if label else "", x, y, pause)
        return x, y

    def click_client_verify(self, x: int, y: int, label: str = "") -> bool:
        """点击并检查画面是否变化（判断点击是否真的生效）。"""
        before = self.capture()
        px, py = self.click_client(x, y, label)
        settle = int((self.cfg.get("click") or {}).get("settle_ms", 400)) / 1000.0
        time.sleep(settle)
        after = self.capture()
        changed = diff_ratio(before, after) >= 0.0015
        if not changed:
            self.log.warning("点击「%s」(%d, %d) 后画面无变化", label, px, py)
        return changed

    def click_rect(self, rect: tuple[int, int, int, int], label: str = "",
                   margin: float = 0.2) -> tuple[int, int]:
        """在匹配矩形内随机取点（默认内缩 20%，避免点到矩形边缘外）。"""
        x, y, w, h = rect
        mx, my = int(w * margin), int(h * margin)
        x0, x1 = x + mx, x + w - mx
        y0, y1 = y + my, y + h - my
        px = random.randint(x0, max(x0, x1 - 1))
        py = random.randint(y0, max(y0, y1 - 1))
        return self.click_client(px, py, label)

    def click_zone(self, zone: dict, label: str = "", margin: float = 0.3) -> tuple[int, int]:
        """在比例安全区内随机取点（0~1）。"""
        width, height = self.size
        zx = float(zone.get("x", 0.3)) * width
        zy = float(zone.get("y", 0.7)) * height
        zw = float(zone.get("w", 0.4)) * width
        zh = float(zone.get("h", 0.2)) * height
        mx, my = zw * margin, zh * margin
        px = random.randint(int(zx + mx), max(int(zx + mx), int(zx + zw - mx)))
        py = random.randint(int(zy + my), max(int(zy + my), int(zy + zh - my)))
        return self.click_client(px, py, label)

    # -- 现场留存 ----------------------------------------------------
    def save_scene(self, tag: str, frame: np.ndarray | None = None) -> Path | None:
        try:
            if frame is None:
                frame = self.capture()
            stamp = time.strftime("%Y%m%d_%H%M%S")
            path = self.save_dir / f"{tag}_{stamp}.png"
            if save_png(path, frame):
                prune_dir(self.save_dir, self.keep_last)
                return path
        except Exception as exc:  # 存图失败不应该影响主流程
            self.log.debug("保存现场截图失败：%s", exc)
        return None

    def close(self) -> None:
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None
