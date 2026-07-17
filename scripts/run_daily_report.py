"""一键执行日报流水线。

顺序固定为：
collection.py -> summarize.py -> publish.py

传入 --skip-publish 时只做采集和总结，适合本地验证、沙盒试运行
或后续由智能体手工汇总周报。
"""

import argparse
import subprocess
import sys
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent


def parse_args() -> argparse.Namespace:
    """解析一键运行参数，并透传 date/config 给子脚本。"""
    parser = argparse.ArgumentParser(description="一键执行日报采集、总结和发布")
    parser.add_argument("--date", help="日报日期，格式 YYYY-MM-DD")
    parser.add_argument("--config", help="配置文件路径")
    parser.add_argument("--skip-publish", action="store_true", help="只采集和总结，不发布")
    return parser.parse_args()


def run(script: str, args: argparse.Namespace) -> None:
    """调用同目录下的子脚本；任何一步失败都会抛出 CalledProcessError。"""
    command = [sys.executable, str(SCRIPT_DIR / script)]
    if args.date:
        command += ["--date", args.date]
    if args.config:
        command += ["--config", args.config]
    subprocess.run(command, check=True)


def main() -> None:
    """按流水线顺序执行，除非用户显式跳过发布。"""
    args = parse_args()
    run("collection.py", args)
    run("summarize.py", args)
    if not args.skip_publish:
        run("publish.py", args)


if __name__ == "__main__":
    main()


