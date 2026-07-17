"""收集日报原始证据并生成过滤后的结构化输入。

这个脚本是日报流水线的第一步：
1. 按 config.json 渲染飞书/lark-cli 命令，采集日历、妙记、文档和群聊等来源。
2. 读取本地 todo.docx、学习文档、Excel 和 AI 使用记录。
3. 对 ACK、系统通知、闲聊、非本人群聊发言做预过滤。
4. 写出 raw.json、filtered.json 和 collection.log，供 summarize.py 使用。

脚本允许外部来源缺失：未配置命令或本地文件不存在时会记录 skipped/missing，
尽量不中断后续本地试运行。
"""

import argparse
import json
import os
import re
import subprocess
import shutil
import zipfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from xml.etree import ElementTree
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config.json"
DEFAULT_CONFIG_EXAMPLE = ROOT / "config.example.json"


DEFAULT_ACK_PATTERNS = {
    "ok", "okay", "收到", "好的", "好", "嗯", "嗯嗯", "了解", "明白", "已阅",
    "辛苦", "谢谢", "多谢", "赞", "1", "是", "对"
}

DEFAULT_SYSTEM_KEYWORDS = ["加入群聊", "撤回了一条消息", "修改群名", "系统通知", "已离开群聊"]


def resolve_path(path_text: str | Path, base: Path = ROOT) -> Path:
    path = Path(os.path.expandvars(str(path_text))).expanduser()
    return path if path.is_absolute() else base / path


def load_config(path: Path) -> dict:
    if not path.exists():
        path = DEFAULT_CONFIG_EXAMPLE
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="收集日报原始数据并做预过滤")
    parser.add_argument("--date", help="日报日期，格式 YYYY-MM-DD；默认今天")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="配置文件路径")
    parser.add_argument("--out-dir", help="输出目录；默认 runs/YYYY-MM-DD")
    return parser.parse_args()


def target_date(value: str | None, config: dict) -> str:
    if value:
        return value
    timezone = config.get("timezone", "Asia/Shanghai")
    today = datetime.now(ZoneInfo(timezone)).date()
    if config.get("default_date_mode") == "yesterday":
        return (today - timedelta(days=1)).isoformat()
    return today.isoformat()


def run_dir(config: dict, day: str, explicit: str | None) -> Path:
    if explicit:
        path = resolve_path(explicit, Path.cwd())
    else:
        path = resolve_path(config.get("runs_dir", ROOT / "runs")) / day
    path.mkdir(parents=True, exist_ok=True)
    return path


def render_command(command: str, day: str, out_dir: Path) -> str:
    """把配置里的日期占位符替换成具体值，兼容 ISO 和 epoch 两类接口。"""
    start = f"{day} 00:00:00"
    end = f"{day} 23:59:59"
    start_iso = f"{day}T00:00:00+08:00"
    end_iso = f"{day}T23:59:59+08:00"
    start_epoch, end_epoch = day_epoch_range(day)
    return command.format(
        date=day,
        start=start,
        end=end,
        start_iso=start_iso,
        end_iso=end_iso,
        start_epoch=start_epoch,
        end_epoch=end_epoch,
        out_dir=str(out_dir),
        ai_usage_doc_token=os.environ.get("AI_USAGE_DOC_TOKEN", ""),
    )


def day_epoch_range(day: str) -> tuple[int, int]:
    parsed = date.fromisoformat(day)
    start_dt = datetime.combine(parsed, time(0, 0, 0))
    end_dt = datetime.combine(parsed, time(23, 59, 59))
    return int(start_dt.timestamp()), int(end_dt.timestamp())


def command_timeout(config: dict) -> int:
    return int(config.get("collection", {}).get("default_timeout_seconds", 180))


def source_definitions(config: dict) -> list[dict]:
    """展开启用的数据源；新版配置使用 feishu.sources。"""
    feishu = config.get("feishu", {})
    if "sources" in feishu:
        return [
            {"name": name, **definition}
            for name, definition in feishu.get("sources", {}).items()
            if definition.get("enabled", True)
        ]
    return [
        {"name": name, "command": command, "enabled": True}
        for name, command in feishu.get("commands", {}).items()
    ]


def run_source(source: dict, day: str, out_dir: Path, timeout: int) -> dict:
    """执行单个外部采集源，并统一包装为 source/items/status 结构。"""
    name = source["name"]
    command = source.get("command", "")
    if not command.strip():
        return {
            "source": name,
            "status": "skipped",
            "items": [],
            "note": "未配置采集命令",
            "purpose": source.get("purpose", ""),
            "pitfalls": source.get("pitfalls", []),
            "required": source.get("required", False),
        }

    cmd = render_command(command, day, out_dir)
    env = os.environ.copy()
    env.setdefault("OPENCLAW_HOME", str(Path.home() / ".openclaw"))
    try:
        result = subprocess.run(
            cmd,
            shell=True,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
        )
    except Exception as exc:
        return {"source": name, "status": "error", "items": [], "error": str(exc)}

    parsed = parse_command_output(result.stdout)
    enrichment = {}
    if name == "minutes" and result.returncode == 0:
        parsed, enrichment = enrich_minutes_with_notes(parsed, out_dir, timeout)
    for item in parsed:
        item.setdefault("source_name", name)
        if source.get("chat_id"):
            item.setdefault("chat_id", source.get("chat_id"))
        if source.get("chat_name"):
            item.setdefault("chat_name", source.get("chat_name"))
    return {
        "source": name,
        "status": "ok" if result.returncode == 0 else "error",
        "returncode": result.returncode,
        "items": parsed,
        "stdout": result.stdout[-4000:],
        "stderr": result.stderr[-4000:],
        "purpose": source.get("purpose", ""),
        "pitfalls": source.get("pitfalls", []),
        "required": source.get("required", False),
        **enrichment,
    }


def extract_minute_token(item: dict) -> str:
    """Return a minute token from common lark-cli minutes search fields."""
    candidates = [
        item.get("minute_token"),
        item.get("token"),
        item.get("id"),
        item.get("minute_url"),
        item.get("url"),
    ]
    for value in candidates:
        if not value:
            continue
        text = str(value).strip()
        if "/minutes/" in text:
            text = text.rstrip("/").split("/minutes/", 1)[-1].split("?", 1)[0]
        if re.fullmatch(r"[a-z0-9]+", text):
            return text
    return ""


def chunked(values: list[str], size: int) -> list[list[str]]:
    return [values[index:index + size] for index in range(0, len(values), size)]


def find_note_records(data) -> list[dict]:
    if isinstance(data, list):
        records: list[dict] = []
        for value in data:
            records.extend(find_note_records(value))
        return records
    if not isinstance(data, dict):
        return []

    records = []
    for key in ("notes", "items", "records", "artifacts"):
        value = data.get(key)
        if isinstance(value, list):
            records.extend([item for item in value if isinstance(item, dict)])

    if data.get("minute_token") or data.get("artifacts"):
        records.append(data)
    if isinstance(data.get("data"), (dict, list)):
        records.extend(find_note_records(data["data"]))
    return records


def enrich_minutes_with_notes(items: list[dict], out_dir: Path, timeout: int) -> tuple[list[dict], dict]:
    tokens = []
    for item in items:
        token = extract_minute_token(item)
        if token:
            item["minute_token"] = token
            tokens.append(token)
    tokens = list(dict.fromkeys(tokens))
    if not tokens:
        return items, {"notes_enrichment_status": "skipped", "notes_enrichment_note": "minutes search 未返回 minute_token"}

    notes_by_token: dict[str, dict] = {}
    errors: list[str] = []
    for token_batch in chunked(tokens, 50):
        command = [
            "lark-cli",
            "vc",
            "+notes",
            "--minute-tokens",
            ",".join(token_batch),
            "--format",
            "json",
            "--output-dir",
            "minutes_notes",
            "--overwrite",
        ]
        try:
            result = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                cwd=out_dir,
                timeout=timeout,
                shell=True,
            )
        except Exception as exc:
            errors.append(str(exc))
            continue
        if result.returncode != 0:
            errors.append(result.stderr[-2000:] or result.stdout[-2000:] or f"vc +notes exited {result.returncode}")
            continue
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            errors.append(f"vc +notes JSON 解析失败: {exc}")
            continue
        for record in find_note_records(payload):
            token = str(record.get("minute_token") or record.get("token") or "").strip()
            if token:
                notes_by_token[token] = record

    for item in items:
        token = item.get("minute_token", "")
        note = notes_by_token.get(token)
        if not note:
            continue
        artifacts = note.get("artifacts") if isinstance(note.get("artifacts"), dict) else {}
        item["notes"] = note
        if artifacts:
            item["summary"] = artifacts.get("summary", item.get("summary"))
            item["todos"] = artifacts.get("todos", item.get("todos"))
            item["chapters"] = artifacts.get("chapters", item.get("chapters"))
            item["keywords"] = artifacts.get("keywords", item.get("keywords"))
            item["transcript_file"] = artifacts.get("transcript_file", item.get("transcript_file"))

    status = "ok" if notes_by_token and not errors else "partial" if notes_by_token else "error"
    enrichment = {
        "notes_enrichment_status": status,
        "notes_requested_count": len(tokens),
        "notes_enriched_count": len(notes_by_token),
    }
    if errors:
        enrichment["notes_enrichment_errors"] = errors[-5:]
    return items, enrichment


def collect_ai_usage_source(config: dict, config_path: str, day: str, out_dir: Path, timeout: int) -> dict:
    """调用 collect_ai_usage.py，并把多 AI 工具使用记录接入日报证据。

    这里不直接解析各 AI 工具的数据，避免 collection.py 变得过重；所有工具适配逻辑都放在
    collect_ai_usage.py 中维护。
    """
    ai_config = config.get("local_sources", {}).get("ai_tool_usage", {})
    if not ai_config.get("enabled", False):
        return {"source": "ai_tool_usage", "status": "skipped", "items": [], "note": "未启用 AI 使用记录采集"}

    command = [
        os.sys.executable,
        str(ROOT / "scripts" / "collect_ai_usage.py"),
        "--date",
        day,
        "--config",
        config_path,
        "--out-dir",
        str(out_dir),
        "--json",
    ]
    if ai_config.get("web", {}).get("enabled", False):
        command.append("--web")
    browser_profiles_dir = Path.home() / ".openclaw" / "browser_profiles"
    profiles_have_data = browser_profiles_dir.exists() and any(browser_profiles_dir.iterdir())
    if profiles_have_data or ai_config.get("web", {}).get("headless", False):
        command.append("--headless")
    ai_timeout = timeout
    if ai_config.get("web", {}).get("enabled", False):
        login_wait_ms = int(ai_config.get("web", {}).get("login_wait_ms", 600000))
        for source in ai_config.get("sources", {}).values():
            if source.get("type") == "web":
                login_wait_ms = max(login_wait_ms, int(source.get("login_wait_ms", 0) or 0))
        ai_timeout = max(timeout, 180 if profiles_have_data else login_wait_ms // 1000 + 180)

    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=ai_timeout,
        )
    except Exception as exc:
        return {
            "source": "ai_tool_usage",
            "status": "error",
            "items": [],
            "error": str(exc),
            "purpose": ai_config.get("purpose", ""),
            "pitfalls": ai_config.get("pitfalls", []),
        }

    return {
        "source": "ai_tool_usage",
        "status": "ok" if result.returncode == 0 else "error",
        "returncode": result.returncode,
        "items": parse_command_output(result.stdout),
        "stdout": result.stdout[-4000:],
        "stderr": result.stderr[-4000:],
        "purpose": ai_config.get("purpose", ""),
        "pitfalls": ai_config.get("pitfalls", []),
        "required": ai_config.get("required", False),
    }


def parse_command_output(text: str) -> list[dict]:
    text = text.strip()
    if not text:
        return []
    try:
        data = json.loads(text)
        return [normalize_item(x) for x in extract_output_items(data)]
    except json.JSONDecodeError:
        pass
    return [{"type": "text", "content": line} for line in text.splitlines() if line.strip()]


def extract_output_items(data) -> list:
    """展开 lark-cli 和本地脚本常见 JSON 输出结构。"""
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return [data]

    candidates = [data]
    if isinstance(data.get("data"), (dict, list)):
        candidates.insert(0, data["data"])

    for candidate in candidates:
        if isinstance(candidate, list):
            return candidate
        if not isinstance(candidate, dict):
            continue
        for key in ("items", "messages", "events", "records", "minutes", "docs"):
            value = candidate.get(key)
            if isinstance(value, list):
                return value
    return [data]


def normalize_item(value) -> dict:
    if isinstance(value, dict):
        return value
    return {"type": "text", "content": str(value)}


def read_todo_file(path_text: str, day: str, source_config: dict | None = None) -> dict:
    """读取本地待办文件；docx 走 XML 解析，避免把二进制当文本。"""
    source_config = source_config or {}
    path = resolve_path(path_text)
    if not path.exists():
        return {
            "source": "local_todo",
            "status": "missing",
            "path": str(path),
            "items": [],
            "purpose": source_config.get("purpose", ""),
            "pitfalls": source_config.get("pitfalls", []),
        }

    try:
        text = read_docx_text(path) if path.suffix.lower() == ".docx" else read_text_fallback(path)
        status = "ok"
        error = ""
    except Exception as exc:
        text = ""
        status = "error"
        error = f"读取 todo 文件失败：{exc}"
    items = extract_today_todo_items(text, day)
    result = {
        "source": "local_todo",
        "status": status,
        "path": str(path),
        "items": items,
        "raw_text": text,
        "purpose": source_config.get("purpose", ""),
        "pitfalls": source_config.get("pitfalls", []),
    }
    if error:
        result["error"] = error
    return result


def read_local_excel(source_config: dict, day: str) -> dict:
    path_text = source_config.get("path", "")
    if not path_text:
        return {"source": "local_excel", "status": "skipped", "items": [], "note": "未配置 Excel 路径"}

    path = resolve_path(path_text)
    if not path.exists():
        return {
            "source": "local_excel",
            "status": "missing",
            "path": str(path),
            "items": [],
            "purpose": source_config.get("purpose", ""),
            "pitfalls": source_config.get("pitfalls", []),
        }

    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        return {
            "source": "local_excel",
            "status": "error",
            "path": str(path),
            "items": [],
            "error": f"缺少 openpyxl: {exc}",
            "purpose": source_config.get("purpose", ""),
            "pitfalls": source_config.get("pitfalls", []),
        }

    workbook = load_workbook(path, data_only=True, read_only=True)
    sheet_name = source_config.get("sheet", "日报")
    sheet = workbook[sheet_name] if sheet_name in workbook.sheetnames else workbook.active
    headers = [str(cell.value).strip() if cell.value is not None else "" for cell in next(sheet.iter_rows(min_row=1, max_row=1))]
    date_column = column_index(headers, source_config.get("date_column", "日期"))
    content_column = column_index(headers, source_config.get("content_column", "事项"))

    items = []
    for row in sheet.iter_rows(min_row=2, values_only=True):
        row_day = normalize_excel_date(row[date_column] if date_column is not None and date_column < len(row) else None)
        content = row[content_column] if content_column is not None and content_column < len(row) else None
        if row_day == day and content:
            items.append({"type": "local_excel_todo", "date": day, "content": str(content).strip()})

    return {
        "source": "local_excel",
        "status": "ok",
        "path": str(path),
        "sheet": sheet.title,
        "items": items,
        "purpose": source_config.get("purpose", ""),
        "pitfalls": source_config.get("pitfalls", []),
    }


def column_index(headers: list[str], name: str) -> int | None:
    for index, header in enumerate(headers):
        if header == name:
            return index
    return None


def normalize_excel_date(value) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if value is None:
        return ""
    text = str(value).strip().replace("/", "-")
    match = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if match:
        year, month, day = match.groups()
        return f"{int(year):04d}-{int(month):02d}-{int(day):02d}"
    return text


def read_text_fallback(path: Path) -> str:
    for encoding in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_bytes().decode("utf-8", errors="ignore")


def read_docx_text(path: Path) -> str:
    """从真正的 .docx zip/XML 包中提取段落文本，避免把二进制内容当文本读。"""
    paragraphs: list[str] = []
    namespace = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with zipfile.ZipFile(path) as archive:
        document_xml = archive.read("word/document.xml")
    root = ElementTree.fromstring(document_xml)
    for paragraph in root.findall(".//w:p", namespace):
        parts: list[str] = []
        for node in paragraph.iter():
            tag = node.tag.rsplit("}", 1)[-1]
            if tag == "t" and node.text:
                parts.append(node.text)
            elif tag == "tab":
                parts.append("\t")
            elif tag == "br":
                parts.append("\n")
        line = "".join(parts).strip()
        if line:
            paragraphs.append(line)
    return "\n".join(paragraphs)


def docx_relationships(archive: zipfile.ZipFile) -> dict[str, str]:
    rels_path = "word/_rels/document.xml.rels"
    if rels_path not in archive.namelist():
        return {}
    rels_root = ElementTree.fromstring(archive.read(rels_path))
    relationships = {}
    for rel in rels_root:
        rel_id = rel.attrib.get("Id", "")
        target = rel.attrib.get("Target", "")
        rel_type = rel.attrib.get("Type", "")
        if rel_id and target and "image" in rel_type:
            relationships[rel_id] = "word/" + target.lstrip("/") if not target.startswith("word/") else target
    return relationships


def paragraph_text_and_images(paragraph, namespace: dict[str, str]) -> tuple[str, list[str]]:
    parts: list[str] = []
    image_ids: list[str] = []
    for node in paragraph.iter():
        tag = node.tag.rsplit("}", 1)[-1]
        if tag == "t" and node.text:
            parts.append(node.text)
        elif tag == "tab":
            parts.append("\t")
        elif tag == "br":
            parts.append("\n")
        elif tag == "blip":
            rel_id = node.attrib.get(f"{{{namespace['r']}}}embed") or node.attrib.get(f"{{{namespace['r']}}}link")
            if rel_id:
                image_ids.append(rel_id)
    return "".join(parts).strip(), image_ids


def read_docx_blocks(path: Path) -> tuple[list[dict], dict[str, str]]:
    namespace = {
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    }
    with zipfile.ZipFile(path) as archive:
        relationships = docx_relationships(archive)
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    blocks: list[dict] = []
    for paragraph in root.findall(".//w:body/w:p", namespace):
        text, image_ids = paragraph_text_and_images(paragraph, namespace)
        if text or image_ids:
            blocks.append({"text": text, "image_ids": image_ids})
    return blocks, relationships


def date_heading_patterns(day: str) -> list[str]:
    parsed = date.fromisoformat(day)
    month = parsed.month
    day_part = parsed.day
    return [
        day,
        day.replace("-", "/"),
        f"{month}.{day_part}",
        f"{month:02d}.{day_part:02d}",
        f"{month}/{day_part}",
        f"{month:02d}/{day_part:02d}",
        f"{month}月{day_part}日",
        f"{month}月{day_part}",
    ]


def is_date_heading(text: str, day: str) -> bool:
    compact = re.sub(r"\s+", "", text)
    if any(pattern in compact for pattern in date_heading_patterns(day)):
        return True
    return bool(re.fullmatch(r"(20\d{2}[-/.年])?\d{1,2}[-/.月]\d{1,2}日?", compact))


def is_specific_day_heading(text: str, day: str) -> bool:
    """严格匹配：只检查文本是否包含目标日期的格式，不匹配其他日期。"""
    compact = re.sub(r"\s+", "", text)
    return any(pattern in compact for pattern in date_heading_patterns(day))


def export_docx_images(path: Path, rel_ids: list[str], relationships: dict[str, str], image_dir: Path) -> list[str]:
    image_paths: list[str] = []
    image_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path) as archive:
        for rel_id in rel_ids:
            member = relationships.get(rel_id)
            if not member or member not in archive.namelist():
                continue
            suffix = Path(member).suffix or ".png"
            out_path = image_dir / f"{path.stem}_{rel_id}{suffix}"
            with archive.open(member) as source, out_path.open("wb") as target:
                shutil.copyfileobj(source, target)
            image_paths.append(str(out_path))
    return image_paths


def extract_day_docx_section(path: Path, day: str, image_dir: Path) -> dict:
    """提取学习文档中目标日期标题下的文字和图片。"""
    blocks, relationships = read_docx_blocks(path)
    selected: list[dict] = []
    active = False
    found_heading = ""
    for block in blocks:
        text = block.get("text", "")
        if text and is_specific_day_heading(text, day):
            if active:
                break
            active = True
            found_heading = text
            selected.append(block)
            continue
        if active and text and is_date_heading(text, "1900-01-01"):
            break
        if active:
            selected.append(block)

    if not selected:
        return {"items": [], "raw_text": "", "images": [], "heading": ""}

    text_lines = [block.get("text", "") for block in selected if block.get("text", "")]
    image_ids: list[str] = []
    for block in selected:
        image_ids.extend(block.get("image_ids", []))
    images = export_docx_images(path, image_ids, relationships, image_dir)
    raw_text = "\n".join(text_lines)
    items = [
        {
            "type": "learning_doc",
            "date": day,
            "document": path.name,
            "heading": found_heading,
            "content": raw_text,
            "images": images,
        }
    ]
    return {"items": items, "raw_text": raw_text, "images": images, "heading": found_heading}


def read_learning_docs(source_config: dict, day: str, out_dir: Path) -> dict:
    """读取学习文档目录，并只保留目标日期段落。"""
    path = resolve_path(source_config.get("path", ""))
    if not path.exists():
        return {
            "source": "learning_docs",
            "status": "missing",
            "path": str(path),
            "items": [],
            "purpose": source_config.get("purpose", ""),
            "pitfalls": source_config.get("pitfalls", []),
        }

    globs = source_config.get("file_globs") or ["*.docx"]
    files: list[Path] = []
    for pattern in globs:
        files.extend(path.glob(pattern) if path.is_dir() else [path])
    files = sorted({file for file in files if file.is_file() and not file.name.startswith("~$")}, key=lambda item: item.name.lower())

    items: list[dict] = []
    errors: list[str] = []
    image_dir = out_dir / "learning_doc_images"
    for file in files:
        try:
            extracted = extract_day_docx_section(file, day, image_dir)
            items.extend(extracted["items"])
        except Exception as exc:
            errors.append(f"{file}: {exc}")

    result = {
        "source": "learning_docs",
        "status": "ok" if not errors else "partial",
        "path": str(path),
        "items": items,
        "raw_count": len(items),
        "purpose": source_config.get("purpose", ""),
        "pitfalls": source_config.get("pitfalls", []),
    }
    if errors:
        result["errors"] = errors
    return result


def extract_today_todo_items(text: str, day: str) -> list[dict]:
    if not text.strip():
        return []

    compact_day = day.replace("-", "/")
    patterns = [day, compact_day, "今天", "今日"]
    lines = [line.strip() for line in text.splitlines() if line.strip()]

    selected = []
    active = False
    for line in lines:
        if any(p in line for p in patterns):
            active = True
            selected.append(line)
            continue
        if re.search(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", line) and active:
            active = False
        if active:
            selected.append(line)

    if not selected:
        selected = lines[-50:]

    return [{"type": "todo", "content": line, "date": day} for line in selected]


def filter_config(config: dict) -> dict:
    return config.get("collection", {}).get("noise_filter", {})


def item_text(item: dict) -> str:
    fields = [
        item.get("content"),
        item.get("text"),
        item.get("title"),
        item.get("summary"),
        item.get("doc_title"),
        item.get("chat_name"),
    ]
    return " ".join(str(field) for field in fields if field)


def configured_self_ids(config: dict) -> set[str]:
    values = [
        config.get("person_open_id"),
        config.get("self_open_id"),
        config.get("person", {}).get("open_id") if isinstance(config.get("person"), dict) else "",
    ]
    return {str(value).strip() for value in values if str(value or "").strip()}


def configured_self_names(config: dict) -> set[str]:
    values = [
        config.get("person_name"),
        config.get("person", {}).get("name") if isinstance(config.get("person"), dict) else "",
    ]
    return {str(value).strip() for value in values if str(value or "").strip()}


def nested_text_values(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, dict):
        texts: list[str] = []
        for child in value.values():
            texts.extend(nested_text_values(child))
        return texts
    if isinstance(value, list):
        texts: list[str] = []
        for child in value:
            texts.extend(nested_text_values(child))
        return texts
    return [str(value)]


def sender_id(item: dict) -> str:
    sender = item.get("sender")
    if isinstance(sender, dict):
        for key in ("id", "open_id", "openId", "sender_id", "user_id"):
            if sender.get(key):
                return str(sender[key]).strip()
    for key in ("sender_id", "sender_open_id", "open_id", "user_id"):
        if item.get(key):
            return str(item[key]).strip()
    return ""


def is_self_sent_message(item: dict, config: dict) -> bool:
    if str(item.get("direction", "")).lower() in {"sent", "self", "out"}:
        return True
    self_ids = configured_self_ids(config)
    return bool(self_ids and sender_id(item) in self_ids)


def mentions_self(item: dict, config: dict) -> bool:
    mention_fields = [
        item.get("mentions"),
        item.get("mentioned_open_ids"),
        item.get("mention_ids"),
        item.get("mention_users"),
    ]
    mention_text = " ".join(text for field in mention_fields for text in nested_text_values(field))
    if not mention_text.strip():
        return False
    if any(value and value in mention_text for value in configured_self_ids(config)):
        return True
    if any(value and value in mention_text for value in configured_self_names(config)):
        return True
    return False


def is_noise(content: str, config: dict, item: dict | None = None) -> bool:
    noise_config = filter_config(config)
    ack_patterns = set(noise_config.get("ack_words", DEFAULT_ACK_PATTERNS))
    system_keywords = noise_config.get("system_keywords", DEFAULT_SYSTEM_KEYWORDS)
    item = item or {}

    normalized = re.sub(r"\s+", "", content).strip().lower()
    if not normalized:
        return True
    if noise_config.get("keep_at_messages", True) and mentions_self(item, config):
        return False
    if noise_config.get("keep_self_sent_messages", True) and is_self_sent_message(item, config):
        return False
    if normalized in ack_patterns:
        return True
    if re.fullmatch(r"[\W_]+", normalized, flags=re.UNICODE):
        return True
    return any(keyword in content for keyword in system_keywords)


def should_keep_item(source_name: str, item: dict, config: dict) -> bool:
    """按来源类型决定证据是否保留，重点防止群聊误归因。"""
    content = item_text(item)
    if is_noise(content, config, item):
        return False

    collection = config.get("collection", {})
    chat_name = str(item.get("chat_name", ""))
    is_im_source = source_name in {"im_chat_index", "im_messages", "group_chats", "private_chats"} or source_name.startswith("im_group_")
    if is_im_source:
        if any(keyword and keyword in chat_name for keyword in collection.get("exclude_chat_keywords", [])):
            return False

    is_group_message_source = source_name in {"im_messages", "group_chats"} or source_name.startswith("im_group_")
    if is_group_message_source:
        if mentions_self(item, config):
            item.setdefault("daily_report_relevance", "mentioned_me")
            return True
        if is_self_sent_message(item, config):
            item.setdefault("daily_report_relevance", "self_sent")
            return True
        return False

    if source_name in {"docs", "edited_docs"}:
        title = str(item.get("doc_title") or item.get("title") or "")
        if any(keyword and keyword in title for keyword in collection.get("doc_title_blacklist", [])):
            return False

    if source_name == "ai_tool_usage":
        return bool(item.get("summary") or item.get("task") or item.get("content"))

    if source_name == "learning_docs":
        return bool(item.get("content") or item.get("images"))

    return True


def filter_items(raw: dict, config: dict) -> dict:
    filtered_sources = []
    for source in raw["sources"]:
        kept = []
        for item in source.get("items", []):
            if should_keep_item(source.get("source", ""), item, config):
                kept.append(item)
        copied = {k: v for k, v in source.items() if k != "items"}
        copied["items"] = kept
        copied["kept_count"] = len(kept)
        copied["raw_count"] = len(source.get("items", []))
        filtered_sources.append(copied)
    return {**raw, "sources": filtered_sources, "filtered_at": datetime.now().isoformat()}


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    """采集所有来源，落 raw，再过滤成 summarize.py 的输入。"""
    args = parse_args()
    config = load_config(Path(args.config))
    day = target_date(args.date, config)
    out_dir = run_dir(config, day, args.out_dir)

    timeout = command_timeout(config)
    sources = [run_source(source, day, out_dir, timeout) for source in source_definitions(config)]

    local_todo_config = config.get("local_sources", {}).get("todo.docx", {})
    todo_path = local_todo_config.get("path") or config.get("todo_file", "data\\todo.docx")
    if local_todo_config.get("enabled", True):
        sources.append(read_todo_file(todo_path, day, local_todo_config))

    local_excel_config = config.get("local_sources", {}).get("local_excel", {})
    if local_excel_config.get("enabled", False):
        sources.append(read_local_excel(local_excel_config, day))

    learning_docs_config = config.get("local_sources", {}).get("learning_docs", {})
    if learning_docs_config.get("enabled", False):
        sources.append(read_learning_docs(learning_docs_config, day, out_dir))

    sources.append(collect_ai_usage_source(config, args.config, day, out_dir, timeout))

    raw = {
        "date": day,
        "person_name": config.get("person_name", ""),
        "collected_at": datetime.now().isoformat(),
        "sources": sources,
        "collection_pitfalls": config.get("feishu", {}).get("pitfalls", []),
    }
    filtered = filter_items(raw, config)

    write_json(out_dir / "raw.json", raw)
    write_json(out_dir / "filtered.json", filtered)
    (out_dir / "collection.log").write_text(f"collected {day}\noutput={out_dir}\n", encoding="utf-8")
    print(str(out_dir))


if __name__ == "__main__":
    main()
