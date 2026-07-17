"""采集多 AI 工具使用记录，供日报的“AI 工作与思考”使用。

支持两类来源：
- 本地文件来源：Codex 客户端、Claude Code、小龙虾导出目录等。
- 网页端来源：ChatGPT、豆包、Kimi、DeepSeek，使用 Playwright 复用登录态抓取可见聊天。

脚本只做采集、脱敏和轻量摘要，不调用大模型；最终润色交给 summarize.py。
collection.py 会把它作为 ai_tool_usage 来源调用，并把输出并入 filtered.json。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / "config.json"
DEFAULT_CONFIG_EXAMPLE = ROOT / "config.example.json"
JSON_SUFFIXES = {".json", ".jsonl"}
HTML_SUFFIXES = {".html", ".htm"}
DEFAULT_NODE_EXE = Path(os.environ.get("DAILY_REPORT_NODE") or shutil.which("node") or "node")
DEFAULT_NODE_MODULES = Path(os.environ.get("DAILY_REPORT_NODE_MODULES") or "node_modules")
LOGIN_FORM_SELECTOR = "input[type='password'], input[type='tel'], input[name*='phone'], input[name*='email']"
LOGIN_ENTRY_SELECTORS = [
    "button:has-text('登录')",
    "a:has-text('登录')",
    "[role='button']:has-text('登录')",
    "button:has-text('Sign in')",
    "a:has-text('Sign in')",
    "[role='button']:has-text('Sign in')",
    "button:has-text('Log in')",
    "a:has-text('Log in')",
    "[role='button']:has-text('Log in')",
    "text=登录",
    "text=Sign in",
    "text=Log in",
]


def resolve_path(path_text: str | Path, base: Path = ROOT) -> Path:
    path = Path(os.path.expandvars(str(path_text))).expanduser()
    return path if path.is_absolute() else base / path


def parse_args() -> argparse.Namespace:
    """解析命令行参数；collection.py 调用时会传入 --json。"""
    parser = argparse.ArgumentParser(description="采集多 AI 工具使用记录")
    parser.add_argument("--date", help="目标日期，格式 YYYY-MM-DD；默认按 config.default_date_mode")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="配置文件路径")
    parser.add_argument("--out-dir", help="输出目录；默认 runs/YYYY-MM-DD")
    parser.add_argument("--json", action="store_true", help="只向 stdout 输出摘要 JSON")
    parser.add_argument("--web", action="store_true", help="启用网页端 Playwright 采集")
    parser.add_argument("--headless", action="store_true", help="网页端采集使用无头模式")
    return parser.parse_args()


def load_config(path: Path) -> dict:
    """加载配置；正式配置不存在时回退到示例配置。"""
    if not path.exists():
        path = DEFAULT_CONFIG_EXAMPLE
    return json.loads(path.read_text(encoding="utf-8"))


def target_date(value: str | None, config: dict) -> str:
    """按配置返回目标日期，日报自动化通常默认跑昨天。"""
    if value:
        return value
    today = datetime.now(ZoneInfo(config.get("timezone", "Asia/Shanghai"))).date()
    if config.get("default_date_mode") == "yesterday":
        return (today - timedelta(days=1)).isoformat()
    return today.isoformat()


def get_run_dir(config: dict, day: str, explicit: str | None) -> Path:
    """确定本次运行目录，并确保存在。"""
    path = resolve_path(explicit, Path.cwd()) if explicit else resolve_path(config.get("runs_dir", ROOT / "runs")) / day
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_text(path: Path) -> str:
    """用常见编码读取文本，兼容 Windows 导出文件。"""
    for encoding in ("utf-8", "utf-8-sig", "gb18030"):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeDecodeError:
            continue
    return path.read_bytes().decode("utf-8", errors="ignore")


def clean_text(text: str) -> str:
    """压缩空白字符，减少网页导出和日志噪声。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def file_matches_day(path: Path, day: str, use_mtime: bool = True) -> bool:
    """判断文件是否属于目标日期，优先文件名，其次修改时间。"""
    path_text = str(path)
    explicit_dates = re.findall(r"20\d{2}-\d{2}-\d{2}", path_text)
    explicit_dates.extend(
        f"{year}-{month}-{day_part}"
        for year, month, day_part in re.findall(r"\\(20\d{2})\\(\d{2})\\(\d{2})\\", path_text)
    )
    if explicit_dates:
        return day in explicit_dates
    if day in path.name or day.replace("-", "") in path.name:
        return True
    if not use_mtime:
        return False
    return datetime.fromtimestamp(path.stat().st_mtime).date().isoformat() == day


def iter_candidate_files(paths: list[str], day: str, globs: list[str], use_mtime: bool) -> list[Path]:
    """扫描本地 AI 工具日志或导出目录。"""
    files: list[Path] = []
    for raw_path in paths:
        root = resolve_path(raw_path)
        if not root.exists():
            continue
        if root.is_file() and file_matches_day(root, day, use_mtime):
            files.append(root)
            continue
        for pattern in globs:
            files.extend(path for path in root.glob(pattern) if path.is_file() and file_matches_day(path, day, use_mtime))
    return sorted(set(files), key=lambda item: str(item).lower())


def should_skip_path(path: Path, settings: dict) -> bool:
    """跳过插件缓存、技能包等非会话文件，避免把工具安装内容当作 AI 使用记录。"""
    path_text = str(path).lower()
    return any(keyword.lower() in path_text for keyword in settings.get("exclude_path_keywords", []))


def strip_html(text: str) -> str:
    """将 HTML 导出转换成纯文本。"""
    text = re.sub(r"<script[\s\S]*?</script>", " ", text, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "\n", text)
    return clean_text(text)


def redact_text(text: str, patterns: list[str]) -> str:
    """按配置脱敏，避免 token、手机号等进入日报证据。"""
    for pattern in patterns:
        text = re.sub(pattern, "[已脱敏]", text)
    return text


def parse_json_records(path: Path) -> list[dict]:
    """解析 JSON/JSONL 聊天导出。"""
    text = read_text(path).strip()
    if not text:
        return []
    if path.suffix.lower() == ".jsonl":
        records = []
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                records.append({"content": line})
        return records
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return [{"content": text}]
    if isinstance(data, list):
        return [item if isinstance(item, dict) else {"content": str(item)} for item in data]
    if isinstance(data, dict):
        for key in ("messages", "items", "conversations", "records"):
            if isinstance(data.get(key), list):
                return [item if isinstance(item, dict) else {"content": str(item)} for item in data[key]]
        return [data]
    return [{"content": str(data)}]


def extract_text(record: dict) -> str:
    """从不同导出结构里抽取可读文本。"""
    # Codex/Claude JSONL 中有大量元数据和工具事件，只保留真正对话相关内容。
    if record.get("type") in {"session_meta", "turn_context", "event_msg"}:
        return ""
    if isinstance(record.get("payload"), dict):
        payload = record["payload"]
        if payload.get("role") in {"developer", "system", "tool"}:
            return ""
        if payload.get("type") not in {None, "message"}:
            return ""

    fields = [record.get(key) for key in ("content", "text", "prompt", "response", "summary", "title")]
    if isinstance(record.get("message"), dict):
        fields.append(record["message"].get("content"))
    if isinstance(record.get("message"), list):
        fields.extend(part.get("text") for part in record["message"] if isinstance(part, dict))
    if isinstance(record.get("content"), list):
        fields.extend(part.get("text") for part in record["content"] if isinstance(part, dict))
    # Codex / Claude Code 的 JSONL 常把正文包在 payload 里，展开一层能显著减少空记录。
    if isinstance(record.get("payload"), dict):
        payload = record["payload"]
        fields.extend(payload.get(key) for key in ("text", "input", "output"))
        if isinstance(payload.get("message"), dict):
            fields.append(payload["message"].get("content"))
        if isinstance(payload.get("message"), list):
            fields.extend(part.get("text") for part in payload["message"] if isinstance(part, dict))
        if isinstance(payload.get("content"), list):
            fields.extend(part.get("text") for part in payload["content"] if isinstance(part, dict))
        elif isinstance(payload.get("content"), str):
            fields.append(payload.get("content"))
    return clean_text("\n".join(str(field) for field in fields if field))


def is_system_noise_text(text: str) -> bool:
    """过滤环境上下文、权限说明、中断标记等不代表实际 AI 工作的文本。"""
    noise_markers = [
        "<environment_context>",
        "<permissions instructions>",
        "<turn_aborted>",
        "<model_switch>",
        "The user interrupted the previous turn",
        "The following is the Codex agent history whose request action you are assessing",
        "You are judging one planned coding-agent action",
        ">>> TRANSCRIPT START",
    ]
    return any(marker in text for marker in noise_markers)


def make_chat(tool: str, source_type: str, title: str, content: str, evidence: str) -> dict:
    """构造统一的原始聊天记录。"""
    return {"tool": tool, "source_type": source_type, "title": title, "content": content, "evidence": evidence}


def parse_file(tool: str, source_type: str, path: Path, settings: dict) -> list[dict]:
    """按文件类型解析本地日志或导出文件。"""
    max_chars = settings.get("max_chars_per_record", 6000)
    redact_patterns = settings.get("redact_patterns", [])
    if path.suffix.lower() == ".jsonl":
        # Codex / Claude Code transcript 通常一个 jsonl 文件就是一个会话，日报里按会话聚合更可读。
        parts = []
        for record in parse_json_records(path):
            text = redact_text(extract_text(record), redact_patterns)
            if is_system_noise_text(text):
                if "Codex agent history whose request action" in text or "judging one planned coding-agent action" in text:
                    return []
                continue
            if text and not is_system_noise_text(text):
                parts.append(text)
        return [make_chat(tool, source_type, path.stem, clean_text("\n\n".join(parts))[:max_chars], str(path))]
    if path.suffix.lower() in JSON_SUFFIXES:
        return [
            make_chat(tool, source_type, str(record.get("title") or path.stem), redact_text(extract_text(record), redact_patterns)[:max_chars], str(path))
            for record in parse_json_records(path)
        ]
    text = read_text(path)
    if path.suffix.lower() in HTML_SUFFIXES:
        text = strip_html(text)
    return [make_chat(tool, source_type, path.stem, redact_text(clean_text(text), redact_patterns)[:max_chars], str(path))]


def collect_local_tool(tool_key: str, source: dict, settings: dict, day: str) -> list[dict]:
    """采集 Codex、Claude Code、小龙虾等本地文件来源。"""
    if not source.get("enabled", False):
        return []
    globs = source.get("file_globs") or ["**/*.json", "**/*.jsonl", "**/*.md", "**/*.txt", "**/*.html"]
    chats = []
    for path in iter_candidate_files(source.get("paths", []), day, globs, source.get("use_mtime", True)):
        if should_skip_path(path, settings):
            continue
        try:
            chats.extend(parse_file(source.get("display_name", tool_key), source.get("type", "local_files"), path, settings))
        except Exception as exc:
            chats.append(make_chat(source.get("display_name", tool_key), source.get("type", "local_files"), path.stem, f"采集失败：{exc}", str(path)))
    return chats


def collect_web_tool(tool_key: str, source: dict, settings: dict, day: str, headless: bool) -> list[dict]:
    """优先用 Python Playwright 采集网页端；缺依赖时回退到 Node 兜底脚本。"""
    if not source.get("enabled", False):
        return []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return collect_web_tool_with_node(tool_key, source, settings, headless, day)

    chats = []
    profile_dir = str(resolve_path(source.get("profile_dir") or Path("browser_profiles") / tool_key))
    source = {**source, "profile_history_target_day": profile_has_target_day_visit(Path(profile_dir), source, day)}
    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(profile_dir, headless=headless, viewport={"width": 1440, "height": 1000}, args=["--no-sandbox"])
        page = context.new_page()
        try:
            page.goto(source.get("url", ""), wait_until="domcontentloaded")
            page.wait_for_timeout(source.get("wait_ms", 3000))
            if page_may_need_login(page):
                login_state = wait_for_manual_login(page, source)
                if login_state == "skipped":
                    context.close()
                    return []
                if login_state != "logged_in":
                    chats.append(make_chat(source.get("display_name", tool_key), "web", "可能未登录", "检测到登录页；已等待手动登录但未确认登录完成。请登录后重新运行日报。", source.get("url", "")))
                    context.close()
                    return chats
        except Exception as exc:
            context.close()
            if is_user_closed_error(exc):
                return []
            chats.append(make_chat(source.get("display_name", tool_key), "web", "网页端采集失败", str(exc), source.get("url", "")))
            return chats
        landing_text = extract_visible_text(page)
        links = collect_sidebar_links(page, source.get("max_chats", settings.get("max_web_chats", 20)))
        undated_history_fallback = False
        if links and not web_history_has_date_markers("\n".join([landing_text[:4000], *[item.get("text", "") for item in links]])):
            fallback_count = int(source.get("undated_history_fallback_chats", settings.get("undated_history_fallback_chats", 3)))
            links = links[:max(0, fallback_count)]
            undated_history_fallback = True
        for index, item in enumerate(links or [{"text": "当前页面", "href": ""}], start=1):
            url = absolutize_url(source.get("base_url", source.get("url", "")), item.get("href", ""))
            try:
                if url:
                    page.goto(url, wait_until="domcontentloaded")
                page.wait_for_timeout(source.get("chat_wait_ms", 2500))
                text = extract_visible_text(page)
                if undated_history_fallback or is_target_day(f"{item['text']}\n{text[:2000]}", day, source.get("strict_date_filter", False), source.get("profile_history_target_day", False)) or source.get("keep_undated_when_logged_in", False):
                    chats.append(make_chat(source.get("display_name", tool_key), "web", item.get("text") or f"会话 {index}", text[: settings.get("max_chars_per_record", 6000)], page.url))
            except Exception as exc:
                if is_user_closed_error(exc):
                    context.close()
                    return chats
                chats.append(make_chat(source.get("display_name", tool_key), "web", item.get("text") or f"会话 {index}", f"采集失败：{exc}", url))
        context.close()
    return chats


def is_user_closed_error(exc: Exception | str) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in ["browser has been closed", "context closed", "page closed", "target closed"])


def collect_web_tool_with_node(tool_key: str, source: dict, settings: dict, headless: bool, day: str) -> list[dict]:
    """Python Playwright 不可用时，使用 bundled Node Playwright 兜底。"""
    node_exe = resolve_path(source.get("node_executable") or DEFAULT_NODE_EXE)
    node_modules = resolve_path(source.get("node_modules") or DEFAULT_NODE_MODULES)
    script = ROOT / "scripts" / "collect_web_ai_usage.js"
    if not node_exe.exists() or not script.exists():
        return [make_chat(source.get("display_name", tool_key), "web", "Playwright 未安装", "未找到 Python Playwright，也未找到 bundled Node Playwright。", source.get("url", ""))]

    profile_dir = resolve_path(source.get("profile_dir") or Path("browser_profiles") / tool_key)
    source = {**source, "profile_history_target_day": profile_has_target_day_visit(profile_dir, source, day)}
    env = os.environ.copy()
    env["PLAYWRIGHT_NODE_MODULES"] = str(node_modules)
    pnpm_node_modules = node_modules / ".pnpm" / "node_modules"
    node_path_parts = [str(node_modules)]
    if pnpm_node_modules.exists():
        node_path_parts.append(str(pnpm_node_modules))
    if env.get("NODE_PATH"):
        node_path_parts.append(env["NODE_PATH"])
    env["NODE_PATH"] = os.pathsep.join(node_path_parts)
    payload = json.dumps({"tool_key": tool_key, "source": source, "settings": settings, "headless": headless, "day": day}, ensure_ascii=False)
    timeout_seconds = int(source.get("headless_timeout_seconds", 90)) if headless else max(180, int(source.get("login_wait_ms", 600000)) // 1000 + 120)
    try:
        result = subprocess.run(
            [str(node_exe), str(script)],
            input=payload,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout_seconds,
        )
    except Exception as exc:
        return [make_chat(source.get("display_name", tool_key), "web", "Node Playwright 采集失败", str(exc), source.get("url", ""))]

    if result.returncode != 0:
        return [make_chat(source.get("display_name", tool_key), "web", "Node Playwright 采集失败", (result.stderr or result.stdout).strip(), source.get("url", ""))]
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return [make_chat(source.get("display_name", tool_key), "web", "Node Playwright 输出解析失败", result.stdout[-2000:], source.get("url", ""))]
    return [
        make_chat(item.get("tool", source.get("display_name", tool_key)), item.get("source_type", "web"), item.get("title", ""), item.get("content", ""), item.get("evidence", source.get("url", "")))
        for item in data
    ]


def page_may_need_login(page) -> bool:
    """通过登录关键词判断当前页面是否还未登录。"""
    url = page.url.lower()
    if any(marker in url for marker in ["login", "sign_in", "signin", "auth/error", "passport"]):
        return True
    body = page.locator("body").inner_text(timeout=5000)
    has_login_words = any(word in body for word in ["手机号", "验证码", "登录", "Sign in", "Log in"])
    has_login_form = page.locator(LOGIN_FORM_SELECTOR).count() > 0
    return (has_login_words and has_login_form) or login_entry_visible(page)


def login_entry_visible(page) -> bool:
    """判断页面是否只有登录入口按钮/链接，但还没弹出手机号或验证码表单。"""
    for selector in LOGIN_ENTRY_SELECTORS:
        try:
            locator = page.locator(selector).first
            if locator.count() > 0 and locator.is_visible(timeout=1000):
                return True
        except Exception:
            continue
    return False


def open_login_panel_if_needed(page, source: dict) -> bool:
    """页面只有“登录”入口时，先点击入口让手机号/验证码登录框出现。"""
    try:
        body = page.locator("body").inner_text(timeout=3000)
    except Exception:
        body = ""
    has_login_form = page.locator(LOGIN_FORM_SELECTOR).count() > 0
    has_login_prompt_words = any(word in body for word in ["手机号", "验证码", "手机验证码", "密码"])
    if has_login_form or has_login_prompt_words:
        return False
    if not any(word in body for word in ["登录", "Sign in", "Log in"]):
        return False

    for selector in LOGIN_ENTRY_SELECTORS:
        try:
            locator = page.locator(selector).first
            if locator.count() == 0 or not locator.is_visible(timeout=1000):
                continue
            locator.click(timeout=3000)
            page.wait_for_timeout(int(source.get("login_panel_wait_ms", 2500)))
            return True
        except Exception:
            continue
    return False


def wait_for_manual_login(page, source: dict) -> str:
    """首次网页端采集时保持浏览器打开，等待用户手动完成登录。"""
    login_wait_ms = int(source.get("login_wait_ms", 600000))
    login_poll_ms = int(source.get("login_poll_ms", 30000))
    elapsed = 0
    open_login_panel_if_needed(page, source)
    while elapsed < login_wait_ms:
        wait_ms = min(login_poll_ms, login_wait_ms - elapsed)
        try:
            page.wait_for_timeout(wait_ms)
            if page.is_closed():
                return "skipped"
        except Exception as exc:
            return "skipped" if is_user_closed_error(exc) else "timeout"
        elapsed += wait_ms
        try:
            needs_login = page_may_need_login(page)
        except Exception as exc:
            return "skipped" if is_user_closed_error(exc) else "timeout"
        if not needs_login:
            page.wait_for_timeout(source.get("wait_ms", 3000))
            return "logged_in"
        open_login_panel_if_needed(page, source)
    return "timeout"


def collect_sidebar_links(page, max_chats: int) -> list[dict]:
    """从网页侧边栏收集历史会话入口，DOM 变动时优先调整这里。"""
    selectors = [
        "a[href^='/c/']",
        "a[href*='/c/']",
        "a[href*='/chat/']",
        "a[href*='chat']",
        "a[href*='conversation']",
        "[data-testid*='conversation'] a",
        "[class*='conversation'] a",
        "[class*='history'] a",
        "[role='listitem'] a",
        "aside a",
        "nav a",
    ]
    items, seen = [], set()
    for selector in selectors:
        try:
            links = page.locator(selector)
            for index in range(min(links.count(), max_chats * 3)):
                link = links.nth(index)
                href = link.get_attribute("href") or ""
                text = clean_text(link.inner_text(timeout=1000))
                key = href or text
                if text and key not in seen:
                    seen.add(key)
                    items.append({"text": text, "href": href})
                    if len(items) >= max_chats:
                        return items
        except Exception:
            continue
    return items


def extract_visible_text(page) -> str:
    """提取聊天主区域文本，选择器兜底到 body。"""
    for selector in ("main", "[class*=chat]", "[class*=conversation]", "body"):
        try:
            locator = page.locator(selector).first
            if locator.count() > 0:
                text = clean_text(locator.inner_text(timeout=3000))
                if len(text) > 100:
                    return text
        except Exception:
            continue
    return clean_text(page.locator("body").inner_text(timeout=5000))


def absolutize_url(base_url: str, href: str) -> str:
    """把相对链接转换为绝对链接。"""
    if not href:
        return ""
    return href if href.startswith("http") else base_url.rstrip("/") + "/" + href.lstrip("/")


def is_target_day(text: str, day: str, strict: bool, history_target_day: bool = False) -> bool:
    """判断网页会话是否属于目标日期；宽松模式保留无法判断日期的会话。"""
    compact = day.replace("-", "/")
    short = day[5:].replace("-", "/")
    if day in text or compact in text or short in text or "今天" in text or "今日" in text:
        return True
    try:
        target = datetime.strptime(day, "%Y-%m-%d").date()
        today = datetime.now().date()
        if target == today - timedelta(days=1) and any(word in text[:2000] for word in ["昨天", "昨日", "Yesterday"]):
            return True
    except Exception:
        pass
    if strict and history_target_day:
        return True
    return False if strict else not any(word in text[:2000] for word in ["昨天", "前天", "天前", "上周"])


def web_history_has_date_markers(text: str) -> bool:
    """判断网页端历史列表是否有日期分组；没有则只取倒排前几个会话。"""
    head = clean_text(text)[:8000]
    if any(word in head for word in ["今天", "今日", "昨天", "昨日", "Today", "Yesterday"]):
        return True
    date_patterns = [
        r"20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?",
        r"\b\d{1,2}[./月]\d{1,2}日?\b",
        r"\b\d{1,2}\s*(分钟前|小时前|天前)\b",
        r"\b(上周|本周|上个月|本月|近\s*\d+\s*天)\b",
    ]
    return any(re.search(pattern, head, flags=re.I) for pattern in date_patterns)


def profile_has_target_day_visit(profile_dir: Path, source: dict, day: str) -> bool:
    """用 Chromium History 判断该网页端 AI 在目标日期是否访问过。"""
    history_path = profile_dir / "Default" / "History"
    if not history_path.exists():
        return False
    host = urlparse(source.get("base_url") or source.get("url") or "").netloc.lower()
    if not host:
        return False
    try:
        target = datetime.strptime(day, "%Y-%m-%d").date()
    except Exception:
        return False
    try:
        conn = sqlite3.connect(f"file:{history_path}?mode=ro", uri=True, timeout=1)
        try:
            rows = conn.execute(
                "select url, last_visit_time from urls where lower(url) like ? order by last_visit_time desc limit 100",
                (f"%{host}%",),
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        return False
    chrome_epoch = datetime(1601, 1, 1)
    for _, visit_time in rows:
        try:
            visit_date = (chrome_epoch + timedelta(microseconds=int(visit_time))).date()
        except Exception:
            continue
        if visit_date == target:
            return True
    return False


def infer_task_title(chat: dict) -> str:
    """从会话标题或正文推断日报可读的任务名。"""
    title = clean_text(chat.get("title", ""))
    if title and not re.fullmatch(r"(conversation|chat|messages?|[0-9a-f-]{8,})", title, flags=re.I):
        return title[:80]
    for line in chat.get("content", "").splitlines():
        line = line.strip("# -*\t ")
        if len(line) >= 6:
            return line[:80]
    return "AI 工具使用记录"


def summarize_chats(chats: list[dict], settings: dict) -> list[dict]:
    """把原始聊天压缩成 summarize.py 可消费的 ai_tool_usage 证据。"""
    max_summary_chars = settings.get("max_summary_chars", 1200)
    items = []
    seen = set()
    for chat in chats:
        summary = clean_text(chat.get("content", ""))[:max_summary_chars]
        if not summary:
            continue
        dedupe_key = (chat.get("tool", ""), chat.get("title", ""), summary[:120])
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        items.append({
            "type": "ai_tool_usage",
            "tool": chat.get("tool", ""),
            "task": infer_task_title(chat),
            "summary": summary,
            "evidence": chat.get("evidence", ""),
            "source_type": chat.get("source_type", ""),
        })
    return items[: settings.get("max_summary_items", 80)]


def main() -> None:
    """按配置采集本地/网页端 AI 记录并写出 raw 与 summary。"""
    args = parse_args()
    config = load_config(Path(args.config))
    day = target_date(args.date, config)
    out_dir = get_run_dir(config, day, args.out_dir)
    ai_config = config.get("local_sources", {}).get("ai_tool_usage", {})
    settings = ai_config.get("settings", {})
    web_config = ai_config.get("web", {})
    chats: list[dict] = []
    sources = ai_config.get("sources", {})
    web_order = web_config.get("order", ["deepseek_web", "kimi_web", "doubao_web", "chatgpt_web"])
    ordered_keys = [key for key in sources if sources[key].get("type") != "web"]
    ordered_keys.extend(key for key in web_order if key in sources)
    ordered_keys.extend(key for key in sources if sources[key].get("type") == "web" and key not in ordered_keys)
    for tool_key in ordered_keys:
        source = sources[tool_key]
        if source.get("type") == "web":
            if args.web or source.get("auto_collect", False):
                merged_source = {**web_config, **source}
                chats.extend(collect_web_tool(tool_key, merged_source, settings, day, args.headless))
        else:
            chats.extend(collect_local_tool(tool_key, source, settings, day))
    summary = summarize_chats(chats, settings)
    (out_dir / "ai_usage_raw.json").write_text(json.dumps(chats, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "ai_usage_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False) if args.json else str(out_dir / "ai_usage_summary.json"))


if __name__ == "__main__":
    main()
