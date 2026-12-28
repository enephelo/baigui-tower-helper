# -*- coding: utf-8 -*-
"""图形界面主窗口。

线程模型：
  Tk 主线程  ←(queue)←  后台线程 BotRunner（截图/匹配/点击）
工作线程只往队列里扔 dict，主线程每 120ms 取一次并更新控件 —— 界面永远不卡。

安全策略：
  只有「达到目标局数 / 达到时长上限 / 门票用尽 / 体力用尽」才可能触发自动关机；
  手动停止、卡死、未知界面、窗口失联一律只响铃提醒，绝不关机。
"""

from __future__ import annotations

import copy
import ctypes
import logging
import os
import queue
import re
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from ..config import ensure_config, load_config
from ..imageio import imread
from ..logger import setup_logging
from ..matcher import TemplateMatcher
from ..paths import app_root, is_frozen, resource_path
from ..persist import DEFAULT_GUI_STATE, load_gui_state, save_gui_state
from ..probe import probe
from ..profiles import (REQUIRED_TEMPLATES, TEMPLATE_LABELS, ProfileStore, valid_name)
from ..shutdown_guard import ShutdownGuard
from ..winio import (GameWindow, WindowLostError, enable_dpi_awareness, find_window,
                     is_process_elevated, is_self_elevated, save_png)
from .assets_panel import AssetsPanel
from .countdown import ShutdownCountdown
from .crop_dialog import CropDialog
from .probe_dialog import ProbeDialog
from .worker import BotRunner, QueueLogHandler

SCORE_ITEMS = (
    ("btn_challenge", "挑战"),
    ("in_battle", "战斗"),
    ("result_win", "结算"),
)


def _mmss(seconds: float) -> str:
    seconds = max(0, int(seconds or 0))
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


class TowerApp(tk.Tk):
    def __init__(self):
        super().__init__()
        # 标题特意避开游戏关键字：旧标题「阴阳师爬塔 · 控制台」会被 "阴阳师" 关键字
        # 与游戏窗口（阴阳师-MuMu模拟器专版）撞车。这里三重保险：改名 + 排除词 + 自进程过滤。
        self.title("百鬼爬塔助手 · 控制台")
        self._apply_icon()
        self._setup_scaling()

        self.root_dir = app_root()
        self.cfg_path = self.root_dir / "config.yaml"
        self.elevated = is_self_elevated()

        # 打包发布后用户很容易把 config.yaml 删掉/挪走：缺文件时自动生成一份默认配置，
        # 不直接闪退（解析失败仍然报错，因为那说明用户改坏了，覆盖掉会丢掉他的改动）。
        self.cfg_created = False
        if not self.cfg_path.is_file():
            try:
                self.cfg_created = ensure_config(self.cfg_path)
            except Exception as exc:
                messagebox.showerror(
                    "找不到配置文件",
                    f"程序目录里没有 config.yaml，自动生成也失败了：\n{exc}\n\n"
                    f"请手动把一份 config.yaml 放到：\n{self.root_dir}\n\n然后重新启动。",
                )
                raise SystemExit(2)

        try:
            self.base_cfg = load_config(self.cfg_path)
        except Exception as exc:
            messagebox.showerror(
                "配置读取失败",
                f"{exc}\n\n路径：{self.cfg_path}\n\n"
                "改好这个文件后重新启动；也可以把它删掉，让程序重新生成一份默认配置。",
            )
            raise SystemExit(2)

        self.gui_state = {**DEFAULT_GUI_STATE, **load_gui_state(self.cfg_path)}
        keep_logs = (self.base_cfg.get("paths") or {}).get("keep_last_logs", 20)
        self.logger = setup_logging(self.root_dir / "logs", logging.INFO, keep_last=keep_logs)
        self.queue: queue.Queue = queue.Queue()
        self._queue_handler = QueueLogHandler(self.queue)
        self._queue_handler.setFormatter(logging.Formatter("%(message)s"))
        self.logger.addHandler(self._queue_handler)

        self.profile_store = ProfileStore(self.root_dir / "profiles", self.logger)
        default_profile = self.profile_store.ensure_default(self.root_dir / "assets")
        wanted = str(self.gui_state.get("profile") or default_profile)
        self.current_profile = wanted if self.profile_store.exists(wanted) else default_profile

        self.runner = BotRunner(self.queue, self.logger)
        self.shutdown_guard = ShutdownGuard(self.logger, int(self.gui_state.get("shutdown_countdown", 60)))
        self.countdown: ShutdownCountdown | None = None
        self.running = False
        self.last_status: dict = {}
        self._status_ts = 0.0
        self._save_job = None
        self._profile_job = None
        self._drain_id = None
        self._clock_id = None
        self._countdown_seconds = int(self.gui_state.get("shutdown_countdown", 60) or 60)

        self._build_vars()
        self._build_ui()
        self._apply_state()
        self._load_profile(self.current_profile, initial=True)
        self._bind_persistence()
        self._apply_geometry()
        self._log_boot()
        if self.cfg_created:
            self.after(400, self._notice_config_created)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.bind("<F5>", lambda _e: self._start_run())
        self.bind("<Escape>", lambda _e: self._stop_run())
        self._drain_id = self.after(120, self._drain_queue)
        self._clock_id = self.after(1000, self._clock)

    # ================================================== 外观
    def _apply_icon(self) -> None:
        """窗口/任务栏图标：打包态读 _MEIPASS 里的 app.ico，源码态读 packaging/app.ico。"""
        try:
            icon = resource_path("app.ico")
            if icon is not None:
                self.iconbitmap(str(icon))
        except Exception:
            pass  # 图标只是观感，任何情况下都不该拦住启动

    def _setup_scaling(self) -> None:
        """必须先开 DPI 感知再算字号，否则 125%/150% 缩放下界面会糊、坐标也会偏。"""
        enable_dpi_awareness()
        # Tk 在 DPI 感知进程里启动时会自己算好缩放；这里只在明显不对时兜底，
        # 注意别用 GetParent(winfo_id()) —— 那是客户区窗口，取不到 dpi 会退回 96 把界面缩成小字。
        try:
            dpi = ctypes.windll.user32.GetDpiForWindow(self.winfo_id()) or 0
            current = float(self.tk.call("tk", "scaling"))
            if dpi and abs(current - dpi / 72.0) > 0.02:
                self.tk.call("tk", "scaling", dpi / 72.0)
        except Exception:
            pass
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkTooltipFont"):
            try:
                tkfont.nametofont(name).configure(family="Microsoft YaHei UI", size=9)
            except Exception:
                pass
        self.minsize(1180, 760)

    def _apply_geometry(self) -> None:
        """恢复上次窗口位置，但要夹到当前屏幕内（换显示器/改分辨率后不能跑到屏幕外）。"""
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        max_w, max_h = max(640, screen_w - 60), max(520, screen_h - 90)
        geometry = str(self.gui_state.get("geometry") or "").strip()

        match = re.match(r"^(\d+)x(\d+)(?:([+-]-?\d+)([+-]-?\d+))?$", geometry)
        if match:
            width = min(int(match.group(1)), max_w)
            height = min(int(match.group(2)), max_h)
            if match.group(3) and match.group(4):
                # Tk 在坐标为负时会输出 "+-90"，直接 int("+-90") 会报 ValueError
                rx = int(match.group(3)[1:]) if match.group(3).startswith("+-") else int(match.group(3))
                ry = int(match.group(4)[1:]) if match.group(4).startswith("+-") else int(match.group(4))
                x = max(0, min(rx, screen_w - width))
                y = max(0, min(ry, screen_h - height))
                self.geometry(f"{width}x{height}+{x}+{y}")
            else:
                self.geometry(f"{width}x{height}")
            return

        width = min(1340, max_w)
        height = min(880, max_h)
        self.geometry(f"{width}x{height}+{max(0, (screen_w - width) // 2)}+{max(0, (screen_h - height) // 3)}")

    def _build_vars(self) -> None:
        self.var_profile = tk.StringVar()
        self.var_keywords = tk.StringVar()
        self.var_runs = tk.StringVar(value="0")
        self.var_minutes = tk.StringVar(value="0")
        self.var_stop_after = tk.BooleanVar(value=True)
        self.var_auto_shutdown = tk.BooleanVar(value=False)
        self.var_alert_sound = tk.BooleanVar(value=True)

    # ================================================== 布局
    def _build_ui(self) -> None:
        # 用 pack 而不是 grid 管根窗口：先给状态栏留位置，再让主体吃掉剩余高度，
        # 否则窗口一矮，最后一行（状态栏）会被挤出可视区。
        self.banner = None
        if not self.elevated:
            self.banner = self._build_banner()
            self.banner.pack(side="top", fill="x")

        self.statusbar = ttk.Label(self, text="", anchor="w", padding=(10, 3),
                                   relief="sunken", font=("Microsoft YaHei UI", 8))
        self.statusbar.pack(side="bottom", fill="x")

        body = ttk.Frame(self, padding=(8, 8, 8, 4))
        body.pack(side="top", fill="both", expand=True)
        body.columnconfigure(0, minsize=300)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)

        left = ttk.Frame(body)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        right = ttk.PanedWindow(body, orient="vertical")
        right.grid(row=0, column=1, sticky="nsew")
        self._paned = right

        self._build_left(left)
        self._build_right(right)
        # PanedWindow 的 weight 只在拉伸时生效；初始 sash 要等窗口真的有高度再摆
        self._sash_placed = False
        right.bind("<Configure>", self._place_sash, add="+")
        self._build_menu()

    def _build_banner(self) -> ttk.Frame:
        frame = tk.Frame(self, background="#8a4b00")
        label = tk.Label(
            frame, background="#8a4b00", foreground="#fff3e0", anchor="w",
            font=("Microsoft YaHei UI", 9),
            text="当前不是管理员权限：《阴阳师》若以管理员运行，模拟点击会被 Windows（UIPI）拦截，表现为“点了没反应”。",
        )
        label.pack(side="left", padx=12, pady=6)
        tk.Button(frame, text="以管理员身份重启", command=self._relaunch_as_admin,
                  background="#ffb74d", activebackground="#ffcc80", relief="flat",
                  padx=10).pack(side="right", padx=10, pady=4)
        return frame

    def _build_left(self, parent: ttk.Frame) -> None:
        # ---- 活动方案 ----
        box = ttk.LabelFrame(parent, text="活动方案", padding=7)
        box.pack(fill="x")
        line = ttk.Frame(box)
        line.pack(fill="x")
        self.profile_combo = ttk.Combobox(line, textvariable=self.var_profile, state="readonly",
                                          width=16, values=[self.current_profile])
        self.profile_combo.pack(side="left", fill="x", expand=True)
        self.profile_combo.bind("<<ComboboxSelected>>", self._on_profile_switch)

        btns = ttk.Frame(box)
        btns.pack(fill="x", pady=(5, 0))
        ttk.Button(btns, text="新建", width=6, command=self._new_profile).pack(side="left")
        ttk.Button(btns, text="删除", width=6, command=self._delete_profile).pack(side="left", padx=4)
        ttk.Button(btns, text="打开目录", width=8, command=self._open_profile_dir).pack(side="left")

        # ---- 游戏窗口 ----
        box = ttk.LabelFrame(parent, text="游戏窗口", padding=7)
        box.pack(fill="x", pady=(7, 0))
        ttk.Label(box, text="标题关键字（英文逗号分隔）", font=("Microsoft YaHei UI", 8),
                  foreground="#666").pack(anchor="w")
        line = ttk.Frame(box)
        line.pack(fill="x", pady=(2, 0))
        ttk.Entry(line, textvariable=self.var_keywords).pack(side="left", fill="x", expand=True)
        ttk.Button(line, text="检测", width=5, command=self._detect_window).pack(side="left", padx=(4, 0))

        # ---- 运行目标（含收尾）----
        box = ttk.LabelFrame(parent, text="运行目标", padding=7)
        box.pack(fill="x", pady=(7, 0))
        grid = ttk.Frame(box)
        grid.pack(fill="x")
        grid.columnconfigure(1, weight=1)

        ttk.Label(grid, text="局数上限").grid(row=0, column=0, sticky="w")
        runline = ttk.Frame(grid)
        runline.grid(row=0, column=1, sticky="w", pady=1)
        ttk.Spinbox(runline, from_=0, to=9999, width=6, textvariable=self.var_runs).pack(side="left")
        ttk.Label(runline, text="0 = 不限", font=("Microsoft YaHei UI", 8),
                  foreground="#8a8a8a").pack(side="left", padx=6)

        ttk.Label(grid, text="时长上限").grid(row=1, column=0, sticky="w")
        timeline = ttk.Frame(grid)
        timeline.grid(row=1, column=1, sticky="w", pady=1)
        ttk.Spinbox(timeline, from_=0, to=1440, width=6, textvariable=self.var_minutes).pack(side="left")
        ttk.Label(timeline, text="分钟，0 = 不限", font=("Microsoft YaHei UI", 8),
                  foreground="#8a8a8a").pack(side="left", padx=6)

        ttk.Checkbutton(box, text="到时长后先打完当前这一局再停", variable=self.var_stop_after
                        ).pack(anchor="w", pady=(3, 0))

        ttk.Checkbutton(box, text="结束后播放提示音（短促一声）",
                        variable=self.var_alert_sound).pack(anchor="w", pady=(4, 0))

        ttk.Separator(box).pack(fill="x", pady=(7, 5))
        ttk.Checkbutton(box, text="全部完成后自动关机（默认不勾）",
                        variable=self.var_auto_shutdown).pack(anchor="w")
        ttk.Label(box,
                  text=f"只在达成目标/门票体力耗尽时关机；停止、卡死、未知界面不关机。\n"
                       f"关机前倒计时 {self._countdown_seconds} 秒，可取消。",
                  font=("Microsoft YaHei UI", 8), foreground="#8a8a8a", justify="left"
                  ).pack(anchor="w", pady=(2, 0))

        # ---- 控制 ----
        ctrl = ttk.Frame(parent)
        ctrl.pack(fill="x", pady=(9, 0))
        self.btn_start = ttk.Button(ctrl, text="开始爬塔  F5", command=self._start_run)
        self.btn_start.pack(fill="x", ipady=5)
        line = ttk.Frame(ctrl)
        line.pack(fill="x", pady=(5, 0))
        self.btn_stop = ttk.Button(line, text="停止  Esc", command=self._stop_run, state="disabled")
        self.btn_stop.pack(side="left", fill="x", expand=True)
        self.btn_probe = ttk.Button(line, text="测试当前识别", command=self._probe_once)
        self.btn_probe.pack(side="left", fill="x", expand=True, padx=(6, 0))

        # ---- 状态 ----
        box = ttk.LabelFrame(parent, text="运行状态", padding=7)
        box.pack(fill="both", expand=True, pady=(9, 0))
        box.columnconfigure(1, weight=1)

        self.lbl_state = ttk.Label(box, text="待机", font=("Microsoft YaHei UI", 11, "bold"))
        self.lbl_state.grid(row=0, column=0, columnspan=2, sticky="w")

        ttk.Label(box, text="识别", foreground="#666").grid(row=1, column=0, sticky="nw", pady=(4, 0))
        self.lbl_detail = ttk.Label(box, text="—", wraplength=250, justify="left")
        self.lbl_detail.grid(row=1, column=1, sticky="w", pady=(4, 0))

        ttk.Label(box, text="分数", foreground="#666").grid(row=2, column=0, sticky="w", pady=(2, 0))
        self.lbl_scores = ttk.Label(box, text="—")
        self.lbl_scores.grid(row=2, column=1, sticky="w", pady=(2, 0))

        # 进度 / 本局 / 累计 挤在同一行：矮窗口下也能全部看见（原来是 3 行，会被裁掉）
        times = ttk.Frame(box)
        times.grid(row=3, column=0, columnspan=2, sticky="w", pady=(3, 0))

        def _pair(text_default: str, label: str):
            ttk.Label(times, text=label, foreground="#666").pack(side="left")
            value = ttk.Label(times, text=text_default)
            value.pack(side="left", padx=(2, 10))
            return value

        self.lbl_progress = _pair("0 / 不限", "进度")
        self.lbl_run = _pair("00:00", "本局")
        self.lbl_total = _pair("00:00", "累计")

        self.lbl_remain = ttk.Label(box, text="", foreground="#8a8a8a",
                                    font=("Microsoft YaHei UI", 8), wraplength=250, justify="left")
        self.lbl_remain.grid(row=4, column=0, columnspan=2, sticky="w", pady=(4, 0))

    def _place_sash(self, event=None) -> None:
        if getattr(self, "_sash_placed", False):
            return
        height = self._paned.winfo_height()
        if height < 200:
            return
        self._paned.sashpos(0, int(height * 0.58))
        self._sash_placed = True

    def _build_right(self, paned: ttk.PanedWindow) -> None:
        assets_wrap = ttk.Frame(paned)
        self.assets = AssetsPanel(assets_wrap, on_upload=self._upload_asset,
                                 on_crop=self._crop_asset, on_clear=self._clear_asset,
                                 on_change=self._on_assets_changed)
        self.assets.pack(fill="both", expand=True)
        paned.add(assets_wrap, weight=3)

        log_wrap = ttk.Frame(paned, padding=(0, 6, 0, 0))
        head = ttk.Frame(log_wrap)
        head.pack(fill="x")
        ttk.Label(head, text="运行日志", font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
        ttk.Button(head, text="清空", width=6, command=self._clear_log).pack(side="right")
        ttk.Button(head, text="打开日志目录", width=11,
                   command=lambda: self._open_dir(self.root_dir / "logs")).pack(side="right", padx=4)

        body = ttk.Frame(log_wrap)
        body.pack(fill="both", expand=True, pady=(4, 0))
        self.log_text = tk.Text(body, height=10, wrap="word", state="disabled",
                                background="#12171f", foreground="#d8dee9",
                                insertbackground="#d8dee9", relief="flat",
                                font=("Consolas", 9))
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self.log_text.tag_configure("time", foreground="#5f6f85")
        self.log_text.tag_configure("info", foreground="#d8dee9")
        self.log_text.tag_configure("warning", foreground="#f0c674")
        self.log_text.tag_configure("error", foreground="#ff8a80")
        self.log_text.tag_configure("debug", foreground="#8794a8")

        paned.add(log_wrap, weight=2)

    def _build_menu(self) -> None:
        menubar = tk.Menu(self)
        m_file = tk.Menu(menubar, tearoff=0)
        m_file.add_command(label="打开程序目录", command=lambda: self._open_dir(self.root_dir))
        m_file.add_command(label="打开方案目录", command=self._open_profile_dir)
        m_file.add_command(label="打开日志目录", command=lambda: self._open_dir(self.root_dir / "logs"))
        m_file.add_command(label="打开截图目录", command=lambda: self._open_dir(self.root_dir / "captures"))
        m_file.add_separator()
        m_file.add_command(label="退出", command=self._on_close)
        menubar.add_cascade(label="文件", menu=m_file)

        m_tool = tk.Menu(menubar, tearoff=0)
        m_tool.add_command(label="检测窗口", command=self._detect_window)
        m_tool.add_command(label="取消待执行的关机", command=self._cancel_shutdown)
        menubar.add_cascade(label="工具", menu=m_tool)
        self.configure(menu=menubar)

    # ================================================== 状态读写
    def _apply_state(self) -> None:
        gs = self.gui_state
        keywords = gs.get("window_keywords") or (self.base_cfg.get("window") or {}).get("title_keywords") or ["阴阳师"]
        self.var_keywords.set(", ".join(str(k) for k in keywords))
        self.var_runs.set(str(gs.get("max_runs", 0)))
        self.var_minutes.set(str(gs.get("max_minutes", 0)))
        self.var_stop_after.set(bool(gs.get("duration_stop_after_run", True)))
        self.var_auto_shutdown.set(bool(gs.get("auto_shutdown", False)))
        self.var_alert_sound.set(bool(gs.get("alert_sound", True)))
        self.var_profile.set(self.current_profile)
        self._refresh_profile_combo()

    def _bind_persistence(self) -> None:
        for var in (self.var_keywords, self.var_runs, self.var_minutes):
            var.trace_add("write", lambda *_a: self._schedule_save())
        for var in (self.var_stop_after, self.var_auto_shutdown, self.var_alert_sound):
            var.trace_add("write", lambda *_a: self._schedule_save())

    def _schedule_save(self) -> None:
        if self._save_job is not None:
            try:
                self.after_cancel(self._save_job)
            except Exception:
                pass
        self._save_job = self.after(800, self._save_now)

    def _save_now(self) -> None:
        self._save_job = None
        state = {
            "profile": self.current_profile,
            "window_keywords": self._keywords(),
            "max_runs": self._int_of(self.var_runs, 0),
            "max_minutes": self._int_of(self.var_minutes, 0),
            "duration_stop_after_run": bool(self.var_stop_after.get()),
            "auto_shutdown": bool(self.var_auto_shutdown.get()),
            "alert_sound": bool(self.var_alert_sound.get()),
            "shutdown_countdown": self._countdown_seconds,
            "geometry": self.geometry(),
        }
        self.gui_state = state
        if not save_gui_state(self.cfg_path, state):
            self.logger.warning("界面状态保存失败（%s 可能只读）", self.cfg_path)

    def _schedule_profile_save(self) -> None:
        if self._profile_job is not None:
            try:
                self.after_cancel(self._profile_job)
            except Exception:
                pass
        self._profile_job = self.after(700, self._save_profile_quiet)

    def _save_profile_quiet(self) -> None:
        self._profile_job = None
        self._save_profile(silent=True)

    def _save_profile(self, silent: bool = False) -> bool:
        try:
            templates = self.assets.collect()
        except ValueError as exc:
            if not silent:
                messagebox.showerror("阈值填错了", str(exc))
            return False
        try:
            data = self.profile_store.load(self.current_profile)
            data["templates"] = templates
            self.profile_store.save(self.current_profile, data)
            return True
        except OSError as exc:
            self.logger.error("保存方案失败：%s", exc)
            return False

    # ================================================== 取值
    @staticmethod
    def _int_of(var: tk.StringVar, default: int) -> int:
        try:
            return max(0, int(str(var.get()).strip()))
        except (TypeError, ValueError):
            return default

    def _window_filter(self) -> dict:
        """config.yaml 里的排除词 / 进程名，统一取默认值（缺省时也安全）。"""
        win = self.base_cfg.get("window") or {}
        return {
            "exclude_keywords": win.get("exclude_keywords") or ["爬塔", "控制台"],
            "exe_names": win.get("exe_names") or [],
        }

    def _keywords(self) -> list[str]:
        raw = self.var_keywords.get().replace("，", ",")
        items = [part.strip() for part in raw.split(",") if part.strip()]
        return items or ["阴阳师"]

    def _client_size_hint(self) -> tuple[int, int] | None:
        try:
            info, _ = find_window(self._keywords(), True, **self._window_filter())
        except Exception:
            return None
        if info and info.box[2] > 0 and info.box[3] > 0:
            return info.box[2], info.box[3]
        return None

    def _build_run_cfg(self) -> dict:
        cfg = copy.deepcopy(self.base_cfg)
        profile = self.profile_store.load(self.current_profile)
        profile_dir = self.profile_store.get(self.current_profile).assets_dir

        cfg.setdefault("paths", {})
        cfg["paths"]["assets"] = str(profile_dir)
        cfg["paths"]["logs"] = str(self.root_dir / "logs")
        cfg.setdefault("capture", {})["save_dir"] = str(self.root_dir / "captures")

        cfg.setdefault("match", {})
        cfg["match"]["templates"] = self.assets.collect()
        cfg["match"].setdefault("default_threshold", 0.82)
        cfg["match"].setdefault("gray", True)

        flow = dict(cfg.get("flow") or {})
        flow.update(profile.get("flow") or {})
        # 界面里勾了「启用」，就说明这个活动有这一屏；对应动作必须一起打开，
        # 否则模板会被加载但状态机分支仍是 disabled，勾了等于没勾。
        templates = cfg["match"]["templates"]
        if templates.get("popup_buff_choice", {}).get("enabled"):
            flow["buff_choice_action"] = "pick_center"
        if templates.get("popup_chest", {}).get("enabled"):
            flow["chest_action"] = "click_center"
        flow["max_runs"] = self._int_of(self.var_runs, 0)
        flow["max_minutes"] = self._int_of(self.var_minutes, 0)
        flow["duration_stop_after_run"] = bool(self.var_stop_after.get())
        cfg["flow"] = flow

        cfg["safe_click_zone"] = dict(profile.get("safe_click_zone") or {})
        cfg["window"] = dict(cfg.get("window") or {})
        cfg["window"]["title_keywords"] = self._keywords()
        cfg["notify"] = dict(cfg.get("notify") or {})
        cfg["notify"]["message_box"] = False   # 界面里不需要额外弹窗
        cfg["notify"]["bell"] = bool(self.var_alert_sound.get())  # 「结束后播放提示音」
        return cfg

    # ================================================== 运行
    def _start_run(self) -> None:
        if self.running:
            return
        if not self._save_profile():
            return

        cfg = self._build_run_cfg()
        folder = Path(cfg["paths"]["assets"])
        missing = [TEMPLATE_LABELS[name] for name in REQUIRED_TEMPLATES
                   if not (folder / f"{name}.png").is_file()]
        if missing:
            messagebox.showwarning(
                "素材不全",
                "缺少必需素材：\n\n  " + "、".join(missing) +
                f"\n\n请在「{self.current_profile}」方案里用「抓图」补上。",
            )
            return

        try:
            info, _ = find_window(cfg["window"]["title_keywords"], True,
                                  exclude_keywords=cfg["window"].get("exclude_keywords"),
                                  exe_names=cfg["window"].get("exe_names"))
        except Exception as exc:
            messagebox.showerror("查找窗口失败", str(exc))
            return
        if info is None:
            messagebox.showerror(
                "找不到游戏窗口",
                f"没有标题包含 {cfg['window']['title_keywords']} 的可见窗口"
                "（已排除含 "
                + " / ".join(cfg["window"].get("exclude_keywords") or [])
                + " 的窗口，也不会匹配本程序自己）。\n\n"
                "先打开《阴阳师》PC 端，再用「检测」确认真实标题。",
            )
            return

        if info.minimized and is_process_elevated(info.pid) and not self.elevated:
            messagebox.showerror(
                "无法还原游戏窗口",
                "游戏窗口处于最小化，且游戏以管理员权限运行、本程序不是。\n\n"
                "Windows（UIPI）会拦截跨权限的窗口还原，点了也不会动。\n"
                "请先点右上角的「以管理员身份重启」，或手动把游戏窗口还原后再开始。",
            )
            return

        if is_process_elevated(info.pid) and not self.elevated:
            if not messagebox.askyesno(
                "权限不足",
                "《阴阳师》以管理员权限运行，本程序不是管理员。\n"
                "Windows 会拦截模拟点击（表现为点了没反应）。\n\n仍然继续吗？",
            ):
                return

        self.assets.set_client_size((info.box[2], info.box[3]))
        self._log("INFO", "目标窗口：%s  %dx%d" % (info.title, info.box[2], info.box[3]))

        runs = self._int_of(self.var_runs, 0)
        minutes = self._int_of(self.var_minutes, 0)
        self._status_reset()
        self._set_running(True)
        self._save_now()
        if not self.runner.start(cfg, runs, minutes):
            self._set_running(False)
            self._log("ERROR", "后台线程已在运行，未能启动")

    def _stop_run(self) -> None:
        if not self.running:
            return
        self._log("WARNING", "已请求停止：等当前动作结束后安全退出（不强杀线程）…")
        self.btn_stop.configure(state="disabled")
        self.runner.stop()

    def _probe_once(self) -> None:
        if self.running:
            return
        if not self._save_profile():
            return
        cfg = self._build_run_cfg()
        self.config(cursor="watch")
        self.update_idletasks()
        window = None
        try:
            window = GameWindow(cfg, self.logger)
            info = window.attach()
            frame = window.capture()
            matcher = TemplateMatcher(cfg.get("match") or {}, Path(cfg["paths"]["assets"]), self.logger)
            missing_required, missing_optional = matcher.load()
            matcher.set_frame(frame)
            result = probe(matcher)

            note = ""
            if missing_required:
                note = "缺少必需素材：" + "、".join(TEMPLATE_LABELS.get(n, n) for n, _ in missing_required)
            elif missing_optional:
                note = "可选素材缺失：" + "、".join(TEMPLATE_LABELS.get(n, n) for n, _ in missing_optional)

            self.assets.set_client_size((info.box[2], info.box[3]))
            self._log("INFO", "单帧识别：%s（客户区 %dx%d）" % (result["state"], info.box[2], info.box[3]))

            def refresh():
                fresh_window = GameWindow(cfg, self.logger)
                try:
                    fresh_window.attach()
                    fresh = fresh_window.capture()
                finally:
                    fresh_window.close()
                matcher.set_frame(fresh)
                return fresh, probe(matcher)

            ProbeDialog(self, frame, result, (info.box[2], info.box[3]), note, refresh)
        except WindowLostError as exc:
            messagebox.showerror("找不到游戏窗口", str(exc))
        except Exception as exc:
            self.logger.error("单帧识别失败：%s", exc)
            messagebox.showerror("识别失败", f"{exc}")
        finally:
            if window is not None:
                window.close()
            self.config(cursor="")

    # ================================================== 队列
    def _drain_queue(self) -> None:
        try:
            while True:
                item = self.queue.get_nowait()
                self._handle_item(item)
        except queue.Empty:
            pass
        self._drain_id = self.after(120, self._drain_queue)

    def _handle_item(self, item) -> None:
        kind = item.get("kind")
        if kind == "log":
            self._append_log(item.get("level", "INFO"), item.get("text", ""))
        elif kind == "status":
            self.last_status = item
            self._status_ts = time.time()
            self._render_status()
        elif kind == "attached":
            size = item.get("size") or (0, 0)
            self.assets.set_client_size(size)
            self._log("INFO", "已附着小游戏窗口：%s  %dx%d" % (item.get("title", ""), size[0], size[1]))
        elif kind == "end":
            self._on_run_end(item)

    def _on_run_end(self, event: dict) -> None:
        self._set_running(False)
        normal = bool(event.get("normal"))
        code = str(event.get("code", ""))
        message = str(event.get("message", ""))
        runs = int(event.get("runs") or 0)
        elapsed = float(event.get("elapsed") or 0)

        self._log("INFO" if normal else "WARNING",
                  "运行结束：%s（完成 %d 局 / %s）" % (message, runs, _mmss(elapsed)))
        self.lbl_state.configure(text="已结束" if normal else "已停止（异常）",
                                 foreground="#1e7a3c" if normal else "#c0392b")
        self.lbl_remain.configure(text=f"{message} · 完成 {runs} 局 / {_mmss(elapsed)}")

        auto = bool(self.var_auto_shutdown.get())
        if normal and auto:
            self._arm_shutdown(event)
        elif normal:
            self._log("INFO", "正常结束；未勾选自动关机，本次不关机")
        elif code == "user_stop":
            self._log("INFO", "已按手动停止结束；按策略不自动关机")
        else:
            self._log("WARNING", "非正常结束（%s），按安全策略跳过自动关机，请人工检查" % code)
            # 后台已经响过（异常暂停响 2 声）就只闪窗口，别再补；没响过才按勾选框决定。
            self._alert_window(ring=False if event.get("belled") else None)

    def _alert_window(self, ring: bool | None = None) -> None:
        """把窗口提上来提醒人工处理。

        ``ring=None`` 时按「结束后播放提示音」勾选决定要不要响；传 False 则只闪窗口。
        """
        if ring is None:
            ring = bool(self.var_alert_sound.get())
        try:
            self.deiconify()
            self.lift()
            self.attributes("-topmost", True)
            self.after(2500, lambda: self.attributes("-topmost", False))
            if ring:
                self.bell()
        except Exception:
            pass

    # ================================================== 自动关机
    def _arm_shutdown(self, event: dict) -> None:
        seconds = self._countdown_seconds
        ok, detail = self.shutdown_guard.arm(seconds)
        if not ok:
            self._log("ERROR", "自动关机安排失败：%s" % detail)
            self._alert_window()
            messagebox.showwarning("自动关机失败", f"没能安排关机：\n{detail}\n\n请手动关机或检查权限。")
            return
        self._log("WARNING", "将在 %d 秒后关机：%s" % (seconds, event.get("message", "")))
        self.countdown = ShutdownCountdown(self, seconds, self._cancel_shutdown)

    def _cancel_shutdown(self) -> None:
        ok, detail = self.shutdown_guard.cancel()
        self.countdown = None
        self._log("WARNING" if ok else "INFO", "取消关机：%s" % detail)

    # ================================================== 状态渲染
    def _status_reset(self) -> None:
        self.last_status = {}
        self.lbl_state.configure(text="启动中…", foreground="#333")
        self.lbl_detail.configure(text="正在附着游戏窗口")
        self.lbl_scores.configure(text="—")
        self.lbl_progress.configure(text="0 / %s" % self._target_str())
        self.lbl_run.configure(text="00:00")
        self.lbl_total.configure(text="00:00")
        self.lbl_remain.configure(text="")

    def _target_str(self) -> str:
        runs = self._int_of(self.var_runs, 0)
        return str(runs) if runs else "不限"

    def _render_status(self) -> None:
        st = self.last_status
        if not st:
            return
        drift = (time.time() - self._status_ts) if self.running else 0.0
        self.lbl_state.configure(text=st.get("state", "—"), foreground="#1f3a5f")
        self.lbl_detail.configure(text=st.get("detail") or "—")

        scores = st.get("scores") or {}
        thresholds = st.get("thresholds") or {}
        parts = []
        for name, label in SCORE_ITEMS:
            if name not in scores:
                parts.append(f"{label} —")
                continue
            score = scores[name]
            mark = "✓" if score >= thresholds.get(name, 0.99) else ""
            parts.append(f"{label} {score:.2f}{mark}")
        self.lbl_scores.configure(text="   ".join(parts))

        max_runs = st.get("max_runs") or 0
        self.lbl_progress.configure(text="%s / %s" % (st.get("runs", 0), max_runs or "不限"))
        self.lbl_run.configure(text=_mmss((st.get("run_elapsed") or 0) + drift))
        self.lbl_total.configure(text=_mmss((st.get("total_elapsed") or 0) + drift))

        minutes = st.get("max_minutes") or 0
        if minutes:
            left = minutes * 60 - ((st.get("total_elapsed") or 0) + drift)
            self.lbl_remain.configure(text="时长额度剩余 %s" % _mmss(left))
        elif st.get("state") == "战斗中":
            self.lbl_remain.configure(text="战斗中：低频轮询，不操作")
        else:
            self.lbl_remain.configure(text="")

    def _clock(self) -> None:
        if self.running and self.last_status:
            self._render_status()
        self.statusbar.configure(
            text="方案：%s   权限：%s   配置：%s" % (
                self.current_profile,
                "管理员" if self.elevated else "普通（可能点不动管理员权限的游戏）",
                self.cfg_path,
            )
        )
        self._clock_id = self.after(1000, self._clock)

    def _set_running(self, running: bool) -> None:
        self.running = running
        self.btn_start.configure(state="disabled" if running else "normal")
        self.btn_probe.configure(state="disabled" if running else "normal")
        self.btn_stop.configure(state="normal" if running else "disabled")
        self.profile_combo.configure(state="disabled" if running else "readonly")
        self.assets.set_editable(not running)
        if running:
            self.lbl_state.configure(text="运行中", foreground="#1e7a3c")

    # ================================================== 日志
    def _log(self, level: str, message: str) -> None:
        getattr(self.logger, level.lower(), self.logger.info)(message)

    def _append_log(self, level: str, text: str) -> None:
        if not text:
            return
        tag = (level or "INFO").lower()
        if tag not in ("info", "warning", "error", "debug"):
            tag = "info"
        self.log_text.configure(state="normal")
        self.log_text.insert("end", time.strftime("%H:%M:%S "), ("time",))
        self.log_text.insert("end", text + "\n", (tag,))
        self.log_text.see("end")
        try:
            lines = int(self.log_text.index("end-1c").split(".")[0])
            if lines > 4000:
                self.log_text.delete("1.0", "1500.0")
        except Exception:
            pass
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _log_boot(self) -> None:
        self._log("INFO", "程序目录：%s" % self.root_dir)
        self._log("INFO", "当前方案：%s" % self.current_profile)
        self._log("INFO", "权限：%s" % ("管理员" if self.elevated else "普通用户"))
        missing = [TEMPLATE_LABELS[name] for name in REQUIRED_TEMPLATES
                   if not (self.profile_store.get(self.current_profile).assets_dir / f"{name}.png").is_file()]
        if missing:
            self._log("WARNING", "缺少必需素材：%s —— 用「抓图」或「上传」补齐后才能启动" % "、".join(missing))
        else:
            self._log("INFO", "必需素材已就绪，可以点「开始爬塔」")
        if not self.elevated:
            self._log("WARNING", "当前非管理员：若游戏以管理员运行，点击会被系统拦截")

    def _notice_config_created(self) -> None:
        """config.yaml 缺失时已自动生成 —— 记日志并提示一次，避免用户以为程序"自己冒出一个配置"。"""
        self._log("WARNING", "未找到 config.yaml，已按内置默认配置生成：%s" % self.cfg_path)
        self._append_log("warning", "已自动生成默认配置（可删掉它重生成，或直接编辑）")
        try:
            messagebox.showinfo(
                "已生成默认配置",
                f"程序目录里没有 config.yaml，已自动生成一份默认配置：\n{self.cfg_path}\n\n"
                "现在可以直接使用。想微调识别阈值、安全点击区等参数，"
                "用记事本打开它、改完重启程序即可。",
                parent=self,
            )
        except Exception:
            pass

    # ================================================== 方案
    def _refresh_profile_combo(self) -> None:
        names = self.profile_store.list()
        self.profile_combo.configure(values=names or [self.current_profile])
        self.var_profile.set(self.current_profile)

    def _load_profile(self, name: str, initial: bool = False) -> None:
        data = self.profile_store.load(name)
        self.current_profile = name
        self.assets.load(self.profile_store.get(name).assets_dir, data["templates"],
                         self._client_size_hint())
        self._refresh_profile_combo()
        if not initial:
            self._log("INFO", "已切换到方案：%s" % name)
        self._schedule_save()

    def _on_profile_switch(self, _event=None) -> None:
        name = self.var_profile.get()
        if not name or name == self.current_profile:
            return
        self._save_profile(silent=True)
        if not self.profile_store.exists(name):
            self._refresh_profile_combo()
            return
        self._load_profile(name)

    def _new_profile(self) -> None:
        name = simpledialog.askstring("新建活动方案", "方案名（例如：本次爬塔活动名）：", parent=self)
        if not name:
            return
        ok, msg = valid_name(name)
        if not ok:
            messagebox.showerror("名称不合法", msg)
            return
        try:
            self.profile_store.create(name.strip())
        except (ValueError, FileExistsError, OSError) as exc:
            messagebox.showerror("新建失败", str(exc))
            return
        self._save_profile(silent=True)
        self._load_profile(name.strip())
        self._log("INFO", "已新建方案：%s（素材目录 profiles/%s）" % (name.strip(), name.strip()))

    def _delete_profile(self) -> None:
        name = self.current_profile
        if not messagebox.askyesno("删除方案", f"确定删除方案「{name}」？\n\n"
                                             "目录会被移到 profiles/.trash/，不会真的抹掉。"):
            return
        try:
            self.profile_store.delete(name)
        except Exception as exc:
            messagebox.showerror("删除失败", str(exc))
            return
        self._log("WARNING", "已删除方案：%s（移到 profiles/.trash/）" % name)
        fallback = self.profile_store.ensure_default(self.root_dir / "assets")
        self._load_profile(fallback)

    def _open_profile_dir(self) -> None:
        self._open_dir(self.profile_store.get(self.current_profile).assets_dir)

    def _open_dir(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))  # noqa: S606 - 仅打开资源管理器
        except Exception as exc:
            messagebox.showerror("打不开目录", f"{path}\n\n{exc}")

    # ================================================== 素材
    def _on_assets_changed(self) -> None:
        self._schedule_profile_save()
        self._schedule_save()

    def _asset_path(self, name: str) -> Path:
        return self.profile_store.get(self.current_profile).assets_dir / f"{name}.png"

    def _upload_asset(self, name: str) -> None:
        path = filedialog.askopenfilename(
            parent=self, title="选择 %s 的模板图片" % TEMPLATE_LABELS.get(name, name),
            filetypes=[("PNG 图片", "*.png"), ("所有图片", "*.png *.bmp *.jpg *.jpeg"), ("所有文件", "*.*")],
        )
        if not path:
            return
        img = imread(path)
        if img is None:
            messagebox.showerror("图片读不出来", f"不是有效的图片文件：\n{path}")
            return
        client = self._client_size_hint()
        h, w = img.shape[:2]
        if client and (w > client[0] or h > client[1]):
            messagebox.showwarning(
                "这张图可能不对",
                f"模板 {w}×{h} 比游戏客户区 {client[0]}×{client[1]} 还大。\n"
                "大概率是整屏截图或经过缩放，匹配会失败。建议改用「抓图」按钮。",
            )
        try:
            if not save_png(self._asset_path(name), img):
                raise OSError("写入失败")
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc))
            return

        row = self.assets.rows.get(name)
        if row is not None and not row.required:
            row.var_enabled.set(True)
        self.assets.refresh_row(name)
        self._save_profile(silent=True)
        self._log("INFO", "已上传模板 %s（%dx%d）" % (TEMPLATE_LABELS.get(name, name), w, h))

    def _grab_client_frame(self):
        cfg = self._build_run_cfg()
        window = None
        try:
            window = GameWindow(cfg, self.logger)
            info = window.attach()
            frame = window.capture()
            self.assets.set_client_size((info.box[2], info.box[3]))
            return frame
        except WindowLostError as exc:
            messagebox.showerror("截图失败", f"{exc}\n\n先打开《阴阳师》PC 端，并确认窗口标题关键字。")
            return None
        except Exception as exc:
            messagebox.showerror("截图失败", str(exc))
            return None
        finally:
            if window is not None:
                window.close()

    def _crop_asset(self, name: str) -> None:
        frame = self._grab_client_frame()
        if frame is None:
            return

        def save(crop) -> None:
            if not save_png(self._asset_path(name), crop):
                raise OSError(f"写入失败：{self._asset_path(name)}")
            row = self.assets.rows.get(name)
            if row is not None and not row.required:
                row.var_enabled.set(True)
            self.assets.refresh_row(name)
            self._save_profile(silent=True)
            self._log("INFO", "已保存模板 %s（%dx%d，原尺寸）" %
                      (TEMPLATE_LABELS.get(name, name), crop.shape[1], crop.shape[0]))

        CropDialog(self, frame, TEMPLATE_LABELS.get(name, name), save, recapture=self._grab_client_frame)

    def _clear_asset(self, name: str) -> None:
        path = self._asset_path(name)
        if path.is_file() and not messagebox.askyesno(
            "清除素材", f"删除 {TEMPLATE_LABELS.get(name, name)} 的模板图？\n{path}"
        ):
            return
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            messagebox.showerror("删除失败", str(exc))
            return
        self.assets.refresh_row(name)
        self._save_profile(silent=True)
        self._log("WARNING", "已清除模板：%s" % TEMPLATE_LABELS.get(name, name))

    # ================================================== 窗口/权限
    def _detect_window(self) -> None:
        keywords = self._keywords()
        try:
            info, candidates = find_window(keywords, True, **self._window_filter())
        except Exception as exc:
            messagebox.showerror("枚举窗口失败", str(exc))
            return
        if info is None:
            self._log("WARNING", "没找到标题包含 %s 的窗口" % keywords)
            excluded = " / ".join(self._window_filter()["exclude_keywords"])
            messagebox.showwarning(
                "没找到",
                f"没有标题包含 {keywords} 的可见窗口（已排除含 {excluded} 的窗口）。\n\n"
                "可用 `python test_pc_env.py --list` 查看全部窗口标题。",
            )
            return
        size = (info.box[2], info.box[3])
        self.assets.set_client_size(size)
        self._log("INFO", "命中窗口：%s  HWND=%s  PID=%s  %dx%d" %
                  (info.title, info.hwnd, info.pid, size[0], size[1]))
        if len(candidates) > 1:
            self._log("WARNING", "共 %d 个候选窗口，已取客户区最大的；其余：%s" %
                      (len(candidates), [c.title for c in candidates[1:4]]))
        elev = is_process_elevated(info.pid)
        if elev is None:
            self._log("WARNING", "读不到游戏进程的权限状态；若点击无效请用管理员方式运行本程序")
        elif elev and not self.elevated:
            self._log("ERROR", "游戏是管理员权限，本程序不是 —— 点击会被 UIPI 拦截")
        else:
            self._log("INFO", "权限一致（游戏：%s）" % ("管理员" if elev else "普通"))

    def _relaunch_as_admin(self) -> None:
        self._save_now()
        self._save_profile(silent=True)
        try:
            if is_frozen():
                exe, params = sys.executable, " ".join(sys.argv[1:])
            else:
                exe = sys.executable
                params = " ".join([f'"{Path(sys.argv[0]).resolve()}"'] + sys.argv[1:])
            ret = ctypes.windll.shell32.ShellExecuteW(
                None, "runas", exe, params, str(self.root_dir), 1
            )
        except Exception as exc:
            messagebox.showerror("提权失败", str(exc))
            return
        if ret > 32:  # >32 表示成功
            self._log("INFO", "已启动管理员实例，本窗口关闭")
            self.destroy()
        elif ret == 5:
            messagebox.showinfo("已取消", "UAC 授权被取消，程序继续以普通权限运行。")
        else:
            messagebox.showerror("提权失败", f"ShellExecuteW 返回 {ret}（1223 = 用户取消了 UAC）")

    # ================================================== 关闭
    def _on_close(self) -> None:
        if self.running:
            if not messagebox.askyesno("正在运行", "爬塔还在运行，确定停止并退出吗？"):
                return
            self.runner.stop()
            deadline = time.time() + 8
            while self.runner.running and time.time() < deadline:
                self.update()
                time.sleep(0.1)
        if self.shutdown_guard.armed:
            self.shutdown_guard.cancel()
        self._save_now()
        self._save_profile(silent=True)
        # 取消所有挂起的 after，否则 Tk 销毁后还会去调用已删除的回调（控制台报 invalid command name）
        for attr in ("_drain_id", "_clock_id", "_save_job", "_profile_job"):
            job = getattr(self, attr, None)
            if job:
                try:
                    self.after_cancel(job)
                except Exception:
                    pass
                setattr(self, attr, None)
        self.destroy()
