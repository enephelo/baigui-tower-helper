# -*- coding: utf-8 -*-
"""日志：控制台实时 + logs/ 文件落盘 + 旧日志自动清理。

落盘策略：
  • 同一天共用一个文件 tower_YYYYMMDD.log（追加写）：不再「打开一次界面就多一个碎文件」；
  • 每次初始化时清理 logs/ 下多余的 tower_*.log / selftest_*.log，只留最近 N 份
    （N = paths.keep_last_logs，默认 20；设 0 表示不清理）。
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from pathlib import Path

_CONSOLE_FMT = "%(asctime)s | %(message)s"
_FILE_FMT = "%(asctime)s | %(levelname)-7s | %(message)s"

# 会被纳入「只留最近 N 份」清理范围的日志文件（两类合在一起算总数）
LOG_NAME_PATTERNS = ("tower_*.log", "selftest_*.log")
DEFAULT_KEEP_LAST_LOGS = 20


def prune_old_logs(log_dir: Path, keep_last: int = DEFAULT_KEEP_LAST_LOGS) -> list[Path]:
    """只保留最近 keep_last 份日志，返回被删除的文件列表。

    • keep_last <= 0 或非法值 → 不清理（非法值按默认 20 处理，0 表示明确关闭清理）；
    • 排序依据 (修改时间, 文件名)，删最旧的；被占用/只读删不掉的直接跳过，不影响启动。
    """
    try:
        keep = int(keep_last)
    except (TypeError, ValueError):
        keep = DEFAULT_KEEP_LAST_LOGS
    log_dir = Path(log_dir)
    if keep <= 0 or not log_dir.is_dir():
        return []

    found: dict[Path, float] = {}
    for pattern in LOG_NAME_PATTERNS:
        for path in log_dir.glob(pattern):
            if not path.is_file():
                continue
            try:
                found[path] = path.stat().st_mtime
            except OSError:
                continue
    if len(found) <= keep:
        return []

    ordered = sorted(found.items(), key=lambda item: (item[1], item[0].name))
    removed: list[Path] = []
    for path, _mtime in ordered[:-keep]:
        try:
            path.unlink()
            removed.append(path)
        except OSError:
            continue
    return removed


def setup_logging(log_dir: Path, level: int = logging.INFO,
                  keep_last: int = DEFAULT_KEEP_LAST_LOGS) -> logging.Logger:
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

    logger = logging.getLogger("tower")
    logger.setLevel(level)
    logger.handlers.clear()
    logger.propagate = False

    # 打包成 --noconsole 的 exe 后 sys.stdout / sys.stderr 都是 None：
    # 这时再挂 StreamHandler 会让 logging 每次 emit 都抛 AttributeError（还会往 None 写 traceback）。
    # 没有流就只落文件，别硬挂。
    if sys.stdout is not None:
        console = logging.StreamHandler(stream=sys.stdout)
        console.setLevel(level)
        console.setFormatter(logging.Formatter(_CONSOLE_FMT, datefmt="%H:%M:%S"))
        logger.addHandler(console)

    # 按天合并：同一天多次启动都追加到同一个文件
    logfile = log_dir / f"tower_{datetime.now():%Y%m%d}.log"
    existed = logfile.is_file() and logfile.stat().st_size > 0
    if existed:
        # 同一天再次启动：直接往文件里写一行会话分隔（绕开 logging 级别，INFO 级也一定落盘），
        # 控制台 / 界面日志框不受影响
        try:
            with logfile.open("a", encoding="utf-8") as fp:
                fp.write(f"---------- 新会话 {datetime.now():%H:%M:%S} ----------\n")
        except OSError:
            pass
    file_handler = logging.FileHandler(logfile, mode="a", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(_FILE_FMT))
    logger.addHandler(file_handler)

    # 清理放在打开文件之后：今天的文件也计入「最近 N 份」，不会出现 N+1 份
    prune_old_logs(log_dir, keep_last)

    logger.debug("日志文件：%s", logfile)
    return logger
