#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""百鬼爬塔助手 · 图形界面入口。

源码态：``python gui.py``
打包态：双击 ``百鬼爬塔助手.exe``（带 UAC 管理员清单，会自动请求管理员权限）

打包自检：``百鬼爬塔助手.exe --selftest [--quiet]``
  检查 cv2 / numpy / mss / yaml / tkinter / winsound 是否都能真正跑起来、
  可写目录是否落在 exe 旁边、随包资源是否带全；结果写进 ``logs/selftest_*.log``。

合规边界：只用图像识别 + 系统级模拟鼠标，不读写游戏内存、不拦截修改封包。
"""

from __future__ import annotations

import sys
import traceback
from pathlib import Path

# 允许从任意工作目录启动（打包后 __file__ 在临时目录，加不加都不影响 import）
try:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
except Exception:
    pass


def main() -> int:
    if "--selftest" in sys.argv:
        return _selftest()

    # DPI 感知必须在创建 Tk 窗口之前设置：
    # 否则 Tk 会按 96 DPI 的虚拟化尺寸建窗，125%/150% 缩放下界面被系统拉伸变糊、
    # 窗口尺寸也会对不上（1200x800 实际只有 960x640）。
    try:
        from src.winio import enable_dpi_awareness

        enable_dpi_awareness()
    except Exception:
        pass

    try:
        from src.gui.app import TowerApp
    except ImportError as exc:
        _fatal(f"依赖缺失：{exc}\n\n请先执行：python -m pip install -r requirements.txt")
        return 2

    try:
        app = TowerApp()
    except SystemExit:
        raise
    except Exception:
        _fatal("启动失败：\n" + traceback.format_exc())
        return 1

    app.mainloop()
    return 0


def _fatal(message: str) -> None:
    print(message)
    try:
        import tkinter.messagebox as mb

        mb.showerror("百鬼爬塔助手 · 启动失败", message)
    except Exception:
        pass


# ------------------------------------------------------------------ 打包自检
def _selftest() -> int:
    """逐项验证打包环境。返回 0 全部通过 / 1 有失败项。"""
    import platform
    from datetime import datetime

    from src.paths import app_root, is_frozen, resource_path

    lines: list[str] = []
    failures: list[str] = []

    def add(text: str = "") -> None:
        lines.append(text)

    def check(name: str, func) -> None:
        try:
            add(f"[ OK ] {name} —— {func()}")
        except Exception as exc:  # noqa: BLE001 - 自检就是要把所有异常都收集成一行
            failures.append(name)
            add(f"[FAIL] {name} —— {exc!r}")

    def mod_cv2() -> str:
        import cv2
        import numpy as np

        # 光 import 不够：matchTemplate（识别）和 imencode/imdecode（中文路径读素材的真实路径）都跑一遍
        img = np.zeros((24, 24), dtype=np.uint8)
        img[8:16, 8:16] = 255
        score = float(cv2.matchTemplate(img, img[8:16, 8:16], cv2.TM_CCOEFF_NORMED).max())
        if score < 0.99:
            raise RuntimeError(f"matchTemplate 结果异常：{score:.3f}")
        ok, buf = cv2.imencode(".png", img)
        if not ok or buf is None:
            raise RuntimeError("imencode 失败（PNG 编解码不可用）")
        back = cv2.imdecode(np.frombuffer(buf.tobytes(), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if back is None or back.shape != img.shape:
            raise RuntimeError("imdecode 失败（中文路径读素材会挂）")
        return f"{cv2.__version__}（matchTemplate + PNG 编解码 OK）"

    def mod_numpy() -> str:
        import numpy as np

        arr = np.arange(9, dtype=np.float32).reshape(3, 3)
        if float(arr.sum()) != 36.0:
            raise RuntimeError("numpy 计算结果异常")
        return np.__version__

    def mod_mss() -> str:
        import mss

        factory = getattr(mss, "MSS", None) or mss.mss  # mss 10.x 起 mss.mss() 已废弃
        with factory() as sct:  # 打不开就是真的抓不了屏，必须报出来
            shot = sct.grab(sct.monitors[1])
        if shot.width <= 0 or shot.height <= 0:
            raise RuntimeError("抓屏尺寸异常")
        return f"{getattr(mss, '__version__', '?')}（{shot.width}x{shot.height}）"

    def mod_yaml() -> str:
        import yaml

        data = yaml.safe_load(yaml.safe_dump({"a": [1, 2], "b": "中文"}, allow_unicode=True))
        if data != {"a": [1, 2], "b": "中文"}:
            raise RuntimeError("yaml 往返结果不一致")
        return yaml.__version__

    def mod_tkinter() -> str:
        import tkinter
        from tkinter import ttk  # noqa: F401 - 确认 ttk 子模块也在

        root = tkinter.Tk()
        try:
            root.withdraw()
            patch = str(root.tk.call("info", "patchlevel"))
        finally:
            root.destroy()
        return f"Tcl/Tk {patch}"

    def mod_winsound() -> str:
        import winsound

        if not hasattr(winsound, "PlaySound"):
            raise RuntimeError("winsound.PlaySound 不存在")
        return "可用（未实际发声）"

    def dir_writable() -> str:
        root = app_root()
        root.mkdir(parents=True, exist_ok=True)
        probe = root / ".selftest_write.tmp"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return str(root)

    def res_config() -> str:
        path = resource_path("config.default.yaml")
        if path is None:
            raise RuntimeError("随包缺少 config.default.yaml（删了 config.yaml 就没法自动重生成）")
        return str(path)

    def res_icon() -> str:
        path = resource_path("app.ico")
        if path is None:
            raise RuntimeError("随包缺少 app.ico")
        return str(path)

    add("百鬼爬塔助手 · 打包自检")
    add("时间：%s" % datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    add("Python %s (%s) / frozen=%s / exe=%s"
        % (platform.python_version(), platform.architecture()[0], is_frozen(), sys.executable))
    add("")
    check("cv2", mod_cv2)
    check("numpy", mod_numpy)
    check("mss", mod_mss)
    check("yaml (PyYAML)", mod_yaml)
    check("tkinter", mod_tkinter)
    check("winsound", mod_winsound)
    check("可写目录（exe 同级）", dir_writable)
    check("内置默认配置", res_config)
    check("内置图标", res_icon)
    add("")
    add("结论：%s" % ("全部通过" if not failures else "失败 %d 项 —— %s" % (len(failures), "、".join(failures))))

    text = "\n".join(lines) + "\n"
    log_path = None
    try:
        log_dir = app_root() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f"selftest_{datetime.now():%Y%m%d_%H%M%S}.log"
        log_path.write_text(text, encoding="utf-8")
        text += f"\n已写入：{log_path}\n"
        # 自检日志也纳入「只留最近 N 份」的清理范围（N 取 config.yaml 的 paths.keep_last_logs）
        try:
            from src.config import load_config
            from src.logger import prune_old_logs

            keep = (load_config(app_root() / "config.yaml").get("paths") or {}).get("keep_last_logs", 20)
            prune_old_logs(log_dir, keep)
        except Exception:
            pass
    except Exception:
        pass

    print(text)
    if sys.stdout is None and "--quiet" not in sys.argv:
        try:
            import tkinter.messagebox as mb

            (mb.showerror if failures else mb.showinfo)("自检结果", text[-1500:])
        except Exception:
            pass
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
