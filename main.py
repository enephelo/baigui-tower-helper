#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阴阳师 PC 桌面端自动爬塔 · 命令行入口（无界面）。

图形界面请用：python gui.py

用法:
  python main.py                    # 按 config.yaml 跑
  python main.py --count 3          # 只跑 3 局（测流程用）
  python main.py --minutes 30       # 最多跑 30 分钟（打完当前这局再停）
  python main.py --dry-run          # 只识别不点击，打印各模板匹配分数
  python main.py --debug            # 打印更细的日志

前置：
  1. python -m pip install -r requirements.txt
  2. python test_pc_env.py          # 先确认截图/点击都正常
  3. 把裁剪好的素材 PNG 放进 profiles/<方案>/（或旧版 assets/）

合规边界：只用图像识别 + 系统级模拟鼠标，不读写游戏内存、不拦截修改封包。
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="阴阳师 PC 桌面端自动爬塔",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python main.py --dry-run\n"
            "  python main.py --count 3\n"
            "  python main.py --minutes 30\n"
            "  python main.py --config my.yaml --count 10\n"
        ),
    )
    parser.add_argument("--config", default=None, help="配置文件路径（默认：程序目录/config.yaml）")
    parser.add_argument("--assets", default=None, help="素材目录（默认取配置里的 paths.assets）")
    parser.add_argument("--count", type=int, default=0, help="目标局数（覆盖 config.flow.max_runs）")
    parser.add_argument("--minutes", type=int, default=None, help="时长上限，分钟；0=不限")
    parser.add_argument("--dry-run", action="store_true", help="只识别当前界面并打印分数，不点击")
    parser.add_argument("--debug", action="store_true", help="输出调试级日志")
    return parser


def main() -> int:
    args = build_parser().parse_args()

    # 延迟导入：让 --help 在没有第三方库时也能用
    try:
        from src.config import load_config
        from src.logger import setup_logging
        from src.matcher import TemplateMatcher
        from src.notify import Notifier
        from src.paths import app_root, resolve_in_root
        from src.state_machine import TowerBot
        from src.winio import GameWindow, enable_dpi_awareness
    except ImportError as exc:
        print(f"[FATAL] 依赖缺失：{exc}\n请先执行: python -m pip install -r requirements.txt")
        return 2

    root = app_root()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s", datefmt="%H:%M:%S")
    logger = logging.getLogger("tower")

    cfg_path = Path(args.config).expanduser() if args.config else root / "config.yaml"
    try:
        cfg = load_config(cfg_path)
        logs_dir = resolve_in_root((cfg.get("paths") or {}).get("logs"), "logs")
        logger = setup_logging(logs_dir, logging.DEBUG if args.debug else logging.INFO,
                               keep_last=(cfg.get("paths") or {}).get("keep_last_logs", 20))
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        logger.error("%s", exc)
        return 2

    # 相对路径统一相对程序目录
    paths_cfg = cfg.setdefault("paths", {})
    assets_dir = resolve_in_root(args.assets or paths_cfg.get("assets"), "assets")
    paths_cfg["assets"] = str(assets_dir)
    paths_cfg["logs"] = str(logs_dir)
    capture_cfg = cfg.setdefault("capture", {})
    capture_cfg["save_dir"] = str(resolve_in_root(capture_cfg.get("save_dir"), "captures"))

    logger.info("DPI：%s", enable_dpi_awareness())

    # ---- 素材校验 ----------------------------------------------------
    matcher = TemplateMatcher(cfg.get("match") or {}, assets_dir, logger)
    missing_required, missing_optional = matcher.load()

    if missing_required:
        logger.error("=" * 60)
        logger.error("缺少 %d 个必需素材，无法启动：", len(missing_required))
        for name, filename in missing_required:
            logger.error("  - %s  ←  模板 %s", filename, name)
        logger.error("请从 captures/ 里的客户区截图裁剪后放进 %s", assets_dir)
        logger.error("裁剪要求：原图原尺寸、不要缩放、只保留该状态独有的特征区域")
        logger.error("图形界面里用「抓图」按钮裁剪最省事")
        logger.error("=" * 60)
        return 2

    if missing_optional:
        logger.warning("以下可选素材缺失，对应分支会被跳过：")
        for name, filename in missing_optional:
            logger.warning("  - %s  ←  模板 %s", filename, name)

    if not matcher.templates:
        logger.error("%s 里没有任何可用素材，请至少提供 btn_challenge.png / in_battle.png / result_win.png", assets_dir)
        return 2

    # ---- 附着窗口 ----------------------------------------------------
    window = GameWindow(cfg, logger)
    try:
        info = window.attach()
    except Exception as exc:
        logger.error("窗口附着失败：%s", exc)
        return 2
    logger.info("客户区 %dx%d @ (%d, %d)", info.box[2], info.box[3], info.box[0], info.box[1])

    # ---- 跑 ----------------------------------------------------------
    notifier = Notifier(cfg.get("notify") or {}, logger)
    bot = TowerBot(cfg, window, matcher, notifier, logger)
    try:
        if args.dry_run:
            return bot.run(dry_run=True)
        code = bot.run(max_runs=args.count or None, max_minutes=args.minutes)
    finally:
        window.close()

    if bot.result:
        logger.info("结束原因：%s（%s）| 完成 %d 局",
                    bot.result["message"],
                    "正常" if bot.result["normal"] else "异常",
                    bot.result["runs"])
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断。")
        sys.exit(130)
