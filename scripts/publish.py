"""发布日报并处理待办回写。

默认配置下只做试运行：读取 runs/YYYY-MM-DD/report.md 和
todos_pending.json，写出 private_message_preview.md 与 publish_result.json。

只有在 config.json 中关闭 publish.dry_run，并配置目标文档/命令后，
才会尝试写飞书文档、发送消息或回写多维表。待确认待办不会自动写入。
"""

import argparse
import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config.json"
DEFAULT_CONFIG_EXAMPLE = ROOT / "config.example.json"


def resolve_path(path_text: str | Path, base: Path = ROOT) -> Path:
    path = Path(os.path.expandvars(str(path_text))).expanduser()
    return path if path.is_absolute() else base / path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="发布日报并处理待办回写")
    parser.add_argument("--date", help="日报日期，格式 YYYY-MM-DD；默认按 config.default_date_mode")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="配置文件路径")
    parser.add_argument("--run-dir", help="运行目录；默认 runs/YYYY-MM-DD")
    parser.add_argument("--confirmed-todos", help="已确认待办 JSON 文件；未提供则不写多维表格")
    return parser.parse_args()


def load_config(path: Path) -> dict:
    if not path.exists():
        path = DEFAULT_CONFIG_EXAMPLE
    return json.loads(path.read_text(encoding="utf-8"))


def target_date(value: str | None, config: dict) -> str:
    if value:
        return value
    timezone = config.get("timezone", "Asia/Shanghai")
    today = datetime.now(ZoneInfo(timezone)).date()
    if config.get("default_date_mode") == "yesterday":
        return (today - timedelta(days=1)).isoformat()
    return today.isoformat()


def get_run_dir(config: dict, day: str, explicit: str | None) -> Path:
    return resolve_path(explicit, Path.cwd()) if explicit else resolve_path(config.get("runs_dir", ROOT / "runs")) / day


def run_command(command: str, **kwargs) -> dict:
    """执行配置中的自定义发布命令；未配置时返回 skipped。"""
    if not command.strip():
        return {"status": "skipped", "note": "未配置命令"}
    rendered = command.format(**kwargs)
    result = subprocess.run(
        rendered,
        shell=True,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    return {
        "status": "ok" if result.returncode == 0 else "error",
        "returncode": result.returncode,
        "stdout": result.stdout[-4000:],
        "stderr": result.stderr[-4000:],
    }


def markdown_daily_payload(day: str, report_text: str) -> str:
    """把日报正文包装成追加到飞书文档里的 Markdown 片段。"""
    return f"\n\n---\n\n## {day} 日报\n\n{report_text.strip()}\n"


def write_report_to_lark_doc(doc_url: str, day: str, report_text: str) -> dict:
    """使用 lark-cli docs +update 将日报追加到飞书文档或 Wiki。"""
    if not doc_url.strip():
        return {"status": "skipped", "note": "未配置 publish.daily_doc.url"}

    command = [
        "lark-cli.cmd",
        "docs",
        "+update",
        "--as",
        "user",
        "--api-version",
        "v2",
        "--doc",
        doc_url,
        "--command",
        "append",
        "--doc-format",
        "markdown",
        "--content",
        "-",
    ]
    result = subprocess.run(
        command,
        input=markdown_daily_payload(day, report_text),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    return {
        "status": "ok" if result.returncode == 0 else "error",
        "returncode": result.returncode,
        "stdout": result.stdout[-4000:],
        "stderr": result.stderr[-4000:],
        "doc_url": doc_url,
    }


def main() -> None:
    """根据 dry_run 配置决定只写预览还是执行真实发布。"""
    args = parse_args()
    config = load_config(Path(args.config))
    day = target_date(args.date, config)
    run_dir = get_run_dir(config, day, args.run_dir)

    report_path = run_dir / "report.md"
    pending_path = run_dir / "todos_pending.json"
    if not report_path.exists():
        raise FileNotFoundError(f"未找到 {report_path}，请先运行 summarize.py")

    publish = config.get("publish", {})
    commands = publish.get("commands", {})
    dry_run = bool(publish.get("dry_run", True))
    report_text = report_path.read_text(encoding="utf-8")
    pending_todos = json.loads(pending_path.read_text(encoding="utf-8")) if pending_path.exists() else []

    results = {
        "date": day,
        "dry_run": dry_run,
        "report_path": str(report_path),
        "pending_todos_count": len(pending_todos),
        "actions": {},
    }

    if dry_run:
        notice_path = run_dir / "private_message_preview.md"
        notice_path.write_text(
            f"日报已生成：{report_path}\n\n待确认待办：{len(pending_todos)} 条\n",
            encoding="utf-8",
        )
        results["actions"]["dry_run"] = {"status": "ok", "notice_preview": str(notice_path)}
    else:
        daily_doc = publish.get("daily_doc", {})
        if daily_doc.get("enabled", False):
            results["actions"]["write_doc"] = write_report_to_lark_doc(daily_doc.get("url", ""), day, report_text)
        else:
            results["actions"]["write_doc"] = run_command(commands.get("write_doc", ""), date=day, report=str(report_path), report_text=report_text)
        results["actions"]["send_message"] = run_command(commands.get("send_message", ""), date=day, report=str(report_path), pending_count=len(pending_todos))

        if args.confirmed_todos:
            confirmed_path = Path(args.confirmed_todos)
            results["actions"]["write_bitable"] = run_command(
                commands.get("write_bitable", ""),
                date=day,
                todos=str(confirmed_path),
            )
        else:
            results["actions"]["write_bitable"] = {"status": "skipped", "note": "没有传入已确认待办，不写入多维表格"}

    (run_dir / "publish_result.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(str(run_dir / "publish_result.json"))


if __name__ == "__main__":
    main()
