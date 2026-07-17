"""基于 filtered.json 生成七段式日报 Markdown。

这是日报流水线的第二步：
1. 读取 collection.py 生成的 filtered.json。
2. 构造带证据和写作规则的提示词。
3. 调用 OpenAI 兼容 API 或 config.llm.command。
4. 成功时写 report.md、M.D日报.md、todos_pending.json。
5. 模型失败时生成本地兜底草稿，保证试运行链路能继续验证。
"""

import argparse
import base64
import json
import mimetypes
import os
import re
import subprocess
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo


# 项目根目录路径
ROOT = Path(__file__).resolve().parents[1]
# 默认配置文件路径
DEFAULT_CONFIG = ROOT / "config.json"
# 配置文件示例路径
DEFAULT_CONFIG_EXAMPLE = ROOT / "config.example.json"


def resolve_path(path_text: str | Path, base: Path = ROOT) -> Path:
    path = Path(os.path.expandvars(str(path_text))).expanduser()
    return path if path.is_absolute() else base / path


def parse_args() -> argparse.Namespace:
    """解析命令行参数
    
    Returns:
        argparse.Namespace: 包含 date、config、run_dir 的参数对象
    """
    parser = argparse.ArgumentParser(description="调用大模型生成七段式日报")
    parser.add_argument("--date", help="日报日期，格式 YYYY-MM-DD；默认按 config.default_date_mode")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="配置文件路径")
    parser.add_argument("--run-dir", help="运行目录；默认 runs/YYYY-MM-DD")
    return parser.parse_args()


def load_config(path: Path) -> dict:
    """加载配置文件
    
    Args:
        path: 配置文件路径，若不存在则使用示例配置
        
    Returns:
        dict: 解析后的配置对象
    """
    if not path.exists():
        path = DEFAULT_CONFIG_EXAMPLE
    return json.loads(path.read_text(encoding="utf-8"))


def target_date(value: str | None, config: dict) -> str:
    """获取目标日期（YYYY-MM-DD 格式）
    
    Args:
        value: 指定的日期字符串，若提供则直接返回
        config: 配置对象
        
    Returns:
        str: ISO 格式的日期字符串
    """
    if value:
        return value
    timezone = config.get("timezone", "Asia/Shanghai")
    today = datetime.now(ZoneInfo(timezone)).date()
    if config.get("default_date_mode") == "yesterday":
        return (today - timedelta(days=1)).isoformat()
    return today.isoformat()


def get_run_dir(config: dict, day: str, explicit: str | None) -> Path:
    """获取本次运行的工作目录
    
    Args:
        config: 配置对象
        day: 日期字符串 (YYYY-MM-DD)
        explicit: 显式指定的运行目录，优先级最高
        
    Returns:
        Path: 运行目录路径
    """
    return resolve_path(explicit, Path.cwd()) if explicit else resolve_path(config.get("runs_dir", ROOT / "runs")) / day


def report_filename(day: str) -> str:
    """生成日报文件名，例如 2026-06-17 -> 6.17日报.md。"""
    date_value = datetime.strptime(day, "%Y-%m-%d").date()
    return f"{date_value.month}.{date_value.day}日报.md"


def get_report_output_path(config: dict, day: str) -> Path | None:
    """获取最终日报输出路径；未配置时只保留运行目录内文件。"""
    output_dir = config.get("report_output_dir")
    if not output_dir:
        return None
    return resolve_path(output_dir) / report_filename(day)


def build_prompt(data: dict) -> str:
    """构建发送给大模型的提示词
    
    Args:
        data: 结构化的采集数据
        
    Returns:
        str: 完整的提示词字符串
    """
    person = data.get("person_name") or "本人"
    # 构建详细的系统提示词，包含日报规则和格式要求
    return f"""你是一个严谨的管理日报助手。请基于下面的结构化证据，为{person}生成中文七段式日报。

硬性规则：
1. 只使用证据中出现的信息，不编造事实和数字。
2. 核心工作事项必须写出“我的动作”。听到的信息不算核心工作。
3. 同一会议内容按含义分流：我的动作进核心事项，业务信息进知识沉淀，观点进管理判断，后续动作进待办，问题进风险。
4. 每条核心事项必须标注“周报价值评级：高/中/低”和评级原因。
5. AI 推断待办只能放入“待确认待办”，不能当成已确认待办。
6. 如果证据不足，明确写“证据不足”或“待确认”。
7. sources 和 collection_pitfalls 中的 pitfalls 是判断约束，不要原样写进日报正文。
8. source=ai_tool_usage 的记录优先归入“3. AI 工作与思考”；不要把 AI 工具流水账直接写进核心工作事项，也不要将AI与用户的交互内容直接写进核心工作事项，要提炼成工作口径和结论。
9. AI 使用记录需要归并成工作口径，例如“用 Codex 修改日报自动化配置”，不要罗列每一次对话。
10. source=learning_docs 的记录来自本地学习文档，只能总结日报日期对应标题下的学习内容；如果记录包含 images，请结合图片内容理解学习材料，不要只写图片路径。
11. AI 使用记录中提到的历史配置问题（例如 OPENAI_API_KEY、飞书命令为空、旧目录路径、dry_run）只能作为“当天排查过的历史上下文”，不能直接当作当前仍存在的问题或待办；只有当前 sources 状态、summary_response 或明确的当前配置证据能证明的问题，才写入风险和待办。

输出必须是 JSON，格式如下：
{{
  "report_markdown": "# {person}工作日报 | {data.get('date')}",
  "pending_todos": [
    {{"todo": "待办内容", "source": "来源", "urgency": "高/中/低", "status": "待确认"}}
  ]
}}

日报正文必须包含这些段落：
0. 今日摘要
1. 时间安排
2. 核心工作事项
3. AI 工作与思考
4. 业务判断与个人观点
5. 业务知识沉淀
6. 待办事项
7. 风险与关注点

结构化证据：
```json
{json.dumps(data, ensure_ascii=False, indent=2)}
```
"""


def call_command(command: str, prompt: str, run_dir: Path) -> str:
    """执行自定义命令生成日报
    
    Args:
        command: 可执行的 shell 命令模板（支持 {prompt} 和 {run_dir} 占位符）
        prompt: 提示词内容
        run_dir: 运行目录
        
    Returns:
        str: 命令的标准输出
        
    Raises:
        RuntimeError: 命令执行失败时抛出
    """
    prompt_path = run_dir / "prompt.md"
    env = os.environ.copy()
    env["DAILY_REPORT_PROMPT"] = prompt
    # 执行命令，使用 shell 解释器，超时时间为 300 秒
    result = subprocess.run(
        command.format(prompt=str(prompt_path), run_dir=str(run_dir)),
        shell=True,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=300,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr or result.stdout)
    return result.stdout


def collect_prompt_images(data: dict, max_images: int) -> list[Path]:
    """收集采集证据中的本地图片路径，用于支持视觉输入的模型。"""
    images: list[Path] = []
    for source in data.get("sources", []):
        for item in source.get("items", []):
            for image_path in item.get("images", []) or []:
                path = Path(image_path)
                if path.exists() and path.is_file():
                    images.append(path)
                if len(images) >= max_images:
                    return images
    return images


def image_content_part(path: Path) -> dict:
    mime_type = mimetypes.guess_type(path.name)[0] or "image/png"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{encoded}"}}


def build_user_message_content(llm: dict, prompt: str, data: dict):
    """如果启用 vision_enabled，将学习文档图片作为多模态输入附加到提示词。"""
    if not llm.get("vision_enabled", False):
        return prompt
    max_images = int(llm.get("max_images", 20))
    images = collect_prompt_images(data, max_images)
    if not images:
        return prompt
    content = [{"type": "text", "text": prompt}]
    for image in images:
        content.append({"type": "text", "text": f"图片证据：{image}"})
        content.append(image_content_part(image))
    return content


def call_openai_compatible(llm: dict, prompt: str, data: dict | None = None) -> str:
    """调用 OpenAI 兼容的大模型 API
    
    Args:
        llm: 大模型配置，包含 api_key_env、base_url、model 等参数
        prompt: 提示词内容
        
    Returns:
        str: 模型返回的生成结果
        
    Raises:
        RuntimeError: API 调用失败或未设置 API Key
    """
    # 从环境变量获取 API Key
    api_key_env = llm.get("api_key_env", "DEEPSEEK_API_KEY")
    api_key = os.environ.get(api_key_env, "")
    if not api_key:
        raise RuntimeError(f"未设置大模型 API Key 环境变量：{api_key_env}")

    # 配置 API 端点和请求载荷
    base_url = llm.get("base_url", "https://api.openai.com/v1").rstrip("/")
    payload = {
        "model": llm.get("model", "gpt-4.1"),
        "messages": [
            {"role": "system", "content": "你只输出合法 JSON，不输出额外解释。"},
            {"role": "user", "content": build_user_message_content(llm, prompt, data or {})},
        ],
        "temperature": 0.2,  # 较低的温度提高输出稳定性
    }
    # 构建 HTTP 请求
    request = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        method="POST",
    )
    # 发送请求并处理响应
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(exc.read().decode("utf-8", errors="replace")) from exc
    return data["choices"][0]["message"]["content"]


def parse_model_output(text: str) -> dict:
    """解析模型返回的 JSON 输出
    
    尝试多种方式解析 JSON，容错能力强。如果都失败则将文本作为 Markdown 返回。
    
    Args:
        text: 模型返回的文本
        
    Returns:
        dict: 包含 report_markdown 和 pending_todos 的字典
    """
    # 先尝试直接解析为 JSON
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # 若直接解析失败，尝试查找文本中的 JSON 块
        match = re.search(r"\{.*\}", text, flags=re.S)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
    # 若 JSON 解析完全失败，将原始文本作为日报 Markdown
    return {"report_markdown": text.strip(), "pending_todos": []}


def fallback_report(data: dict, error: str) -> dict:
    """生成后备日报（当大模型调用失败时使用）
    
    Args:
        data: 采集的原始数据
        error: 错误信息
        
    Returns:
        dict: 包含后备日报内容和待办列表的字典
    """
    # 构建日报标题
    title = f"# {data.get('person_name') or '个人'}工作日报 | {data.get('date')}"
    source_lines = []
    for source in data.get("sources", []):
        source_lines.append(f"- {source.get('source')}: {source.get('kept_count', 0)} 条有效记录，状态 {source.get('status')}")
    body = f"""{title}

## 0. 今日管理摘要

大模型暂未成功调用，本报告为本地兜底草稿。已完成数据采集和预过滤，需要补充模型总结后再作为正式日报使用。

## 1. 时间安排

| 事项 | 时长 | 类型 | 是否有纪要 |
| --- | --- | --- | --- |
| 待模型提炼 | 待确认 | 待确认 | 待确认 |

## 2. 核心工作事项

- 事项：待模型根据证据提炼
- 我的动作：待确认
- 结果/影响：待确认
- 证据：见 `filtered.json`
- 周报价值评级：低
- 评级原因：当前为兜底草稿，证据尚未提炼

## 3. AI 工作与思考

- 大模型调用失败：{error}

## 4. 业务判断与个人观点

- 待确认

## 5. 业务知识沉淀

- 待确认

## 6. 待办事项

### 已确认待办
- 暂无

### 待确认待办
- 待模型提炼

## 7. 风险与关注点

- 风险项：日报仍处于本地兜底状态
- 可能影响：无法直接作为正式日报发布
- 应对建议：检查大模型配置后重新运行 `summarize.py`

## 采集概览

{chr(10).join(source_lines)}
"""
    return {"report_markdown": body, "pending_todos": []}


def main() -> None:
    """主函数：协调整个日报生成流程
    
    1. 解析命令行参数和加载配置
    2. 确定运行日期和工作目录
    3. 加载采集的过滤数据
    4. 调用大模型生成日报
    5. 保存结果到文件
    """
    # 解析参数并加载配置
    args = parse_args()
    config = load_config(Path(args.config))
    day = target_date(args.date, config)
    run_dir = get_run_dir(config, day, args.run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)

    # 加载采集阶段输出的过滤数据
    data_path = run_dir / "filtered.json"
    if not data_path.exists():
        raise FileNotFoundError(f"未找到 {data_path}，请先运行 collection.py")

    # 构建提示词
    data = json.loads(data_path.read_text(encoding="utf-8"))
    prompt = build_prompt(data)
    (run_dir / "prompt.md").write_text(prompt, encoding="utf-8")

    # 调用大模型（支持自定义命令或 OpenAI 兼容 API）
    llm = config.get("llm", {})
    try:
        warning = ""
        if llm.get("command"):
            response_text = call_command(llm["command"], prompt, run_dir)
        else:
            try:
                response_text = call_openai_compatible(llm, prompt, data)
            except Exception as vision_exc:
                if not llm.get("vision_enabled", False):
                    raise
                fallback_llm = {**llm, "vision_enabled": False}
                response_text = call_openai_compatible(fallback_llm, prompt, data)
                warning = f"图片输入调用失败，已降级为纯文本重试：{vision_exc}"
        parsed = parse_model_output(response_text)
        raw_response = {"ok": True, "response": response_text}
        if warning:
            raw_response["warning"] = warning
    except Exception as exc:
        # 调用失败时生成后备日报
        parsed = fallback_report(data, str(exc))
        raw_response = {"ok": False, "error": str(exc)}

    # 将结果写入文件
    report_markdown = parsed.get("report_markdown", "")
    dated_report_path = run_dir / report_filename(day)
    (run_dir / "summary_response.json").write_text(json.dumps(raw_response, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "report.md").write_text(report_markdown, encoding="utf-8")
    dated_report_path.write_text(report_markdown, encoding="utf-8")
    (run_dir / "todos_pending.json").write_text(json.dumps(parsed.get("pending_todos", []), ensure_ascii=False, indent=2), encoding="utf-8")
    report_output_path = get_report_output_path(config, day)
    if report_output_path:
        report_output_path.parent.mkdir(parents=True, exist_ok=True)
        report_output_path.write_text(report_markdown, encoding="utf-8")
    # 输出日报文件路径
    print(str(report_output_path or dated_report_path))


if __name__ == "__main__":
    main()
