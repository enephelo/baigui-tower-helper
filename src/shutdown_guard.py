# -*- coding: utf-8 -*-
"""安全关机：倒计时关机 + 一键取消。

策略（刻意做得很保守）：
  • 只有「正常结束」才允许调用本模块，异常暂停一律不关机（判断在 GUI 侧）。
  • 先 `shutdown /s /t N`，把系统自带的倒计时当第一道保险。
  • 界面再弹一个置顶倒计时窗，「取消关机」立刻 `shutdown /a`。
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time

CREATE_NO_WINDOW = 0x08000000
IS_WIN = sys.platform == "win32"


def _decode(raw: bytes) -> str:
    for enc in ("gbk", "utf-8", "latin-1"):
        try:
            return raw.decode(enc).strip()
        except UnicodeDecodeError:
            continue
    return ""


class ShutdownGuard:
    def __init__(self, logger, delay_seconds: int = 60):
        self.log = logger
        self.delay = int(delay_seconds)
        self.armed = False
        self.deadline = 0.0

    # -- 内部 --------------------------------------------------------
    def _run(self, args: list[str]) -> tuple[int, str]:
        try:
            proc = subprocess.run(
                args,
                capture_output=True,
                creationflags=CREATE_NO_WINDOW if IS_WIN else 0,
                timeout=15,
            )
        except Exception as exc:
            return -1, f"调用失败：{exc}"
        text = (_decode(proc.stdout or b"") + " " + _decode(proc.stderr or b"")).strip()
        return proc.returncode, text

    @staticmethod
    def _is_admin() -> bool:
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False

    # -- 对外 --------------------------------------------------------
    def arm(self, seconds: int | None = None) -> tuple[bool, str]:
        """发起倒计时关机。返回 (是否成功, 说明)。"""
        if not IS_WIN:
            return False, "自动关机仅支持 Windows"
        seconds = int(seconds if seconds else self.delay)
        if self.armed and time.time() < self.deadline:
            return True, f"关机已在倒计时中（剩余 {int(self.deadline - time.time())} 秒）"

        code, text = self._run([
            "shutdown", "/s", "/t", str(seconds),
            "/c", "阴阳师爬塔已完成，系统将在倒计时结束后关机（可在程序里取消）",
        ])
        if code == 0:
            self.armed = True
            self.deadline = time.time() + seconds
            self.log.warning("已发起关机：%d 秒后关闭系统（shutdown /s /t %d）", seconds, seconds)
            return True, f"已安排 {seconds} 秒后关机"
        self.armed = False
        hint = "（需要管理员权限）" if not self._is_admin() and "拒绝" in text else ""
        self.log.error("发起关机失败（code=%s）：%s%s", code, text or "无输出", hint)
        return False, text or f"shutdown 返回 {code}"

    def cancel(self) -> tuple[bool, str]:
        """取消关机。返回 (是否成功, 说明)。"""
        if not IS_WIN:
            return False, "仅支持 Windows"
        code, text = self._run(["shutdown", "/a"])
        if code == 0:
            self.armed = False
            self.deadline = 0.0
            self.log.warning("已取消关机（shutdown /a）")
            return True, "已取消关机"
        # 1116 = 没有正在进行的关机
        self.armed = False
        self.deadline = 0.0
        self.log.info("取消关机返回 code=%s：%s", code, text or "无输出")
        return False, text or f"shutdown /a 返回 {code}"

    def remaining(self) -> int:
        if not self.armed:
            return 0
        return max(0, int(self.deadline - time.time()))
