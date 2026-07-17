# auto-daily-report

把飞书、本地待办、学习文档和 AI 工具使用记录汇总成个人日报，并支持由智能体继续归并成周报 Markdown 的技能模板。

## 适合做什么

- 生成七段式个人日报。
- 把多天日报、`runs/YYYY-MM-DD/filtered.json` 和本地材料汇总成周报。
- 在没有飞书环境时，用本地沙盒试运行验证采集、总结和 Markdown 落盘链路。
- 把 AI 工具使用记录整理成“AI 工作与思考”，而不是工具流水账。

## 目录结构

```text
SKILL.md                  # 智能体识别和执行本技能的标准说明
config.json               # 数据源、模型、发布和过滤规则
SETUP.md                  # 分享版配置说明
scripts/
  collection.py           # 采集单日证据并预过滤
  summarize.py            # 调用模型或兜底逻辑生成日报 Markdown
  publish.py              # 试运行预览或发布日报
  run_daily_report.py     # 一键执行 collection -> summarize -> publish
  collect_ai_usage.py     # 采集本地和网页端 AI 使用记录
  collect_web_ai_usage.js # Node/Playwright 网页端采集兜底脚本
```

运行后常见产物：

```text
runs/YYYY-MM-DD/raw.json
runs/YYYY-MM-DD/filtered.json
runs/YYYY-MM-DD/report.md
runs/YYYY-MM-DD/todos_pending.json
outputs/M.D日报.md
outputs/YYYY-WW周报.md
```

## 最小使用方式

只生成本地日报、不发布：

```bash
python scripts/run_daily_report.py --date YYYY-MM-DD --skip-publish
```

拆开运行：

```bash
python scripts/collection.py --date YYYY-MM-DD
python scripts/summarize.py --date YYYY-MM-DD
python scripts/publish.py --date YYYY-MM-DD
```

不传 `--date` 时，脚本按 `config.json.default_date_mode` 计算目标日期；当前默认是 `yesterday`。

## 无飞书环境怎么试

默认 `publish.dry_run=true`，不会真实写入飞书。没有飞书、没有 `lark-cli` 或没有模型 API key 时，可以先关闭外部数据源，只验证本地链路。

推荐做法：

1. 在临时配置里关闭 `feishu.sources.*.enabled` 和网页端 AI 采集。
2. 设置临时 `runs_dir` 和 `report_output_dir`。
3. 执行：

```bash
python scripts/run_daily_report.py --date YYYY-MM-DD --config /path/to/sandbox-config.json --skip-publish
```

如果缺少大模型 API key，`summarize.py` 会生成兜底日报草稿，仍可用于检查产物目录和 Markdown 写入。

## 配置重点

必看字段：

- `timezone`：日期计算时区。
- `person_name`：本人姓名，用于归因和 @ 判断。
- `person_open_id`：飞书 open_id，用于过滤群聊里非本人消息。
- `default_date_mode`：默认日期，通常是 `yesterday`。
- `todo_file`：本地待办文件，默认 `data\todo.docx`。
- `runs_dir`：运行产物目录。
- `report_output_dir`：日报输出目录。
- `llm.base_url`、`llm.model`、`llm.api_key_env`：模型配置。
- `publish.dry_run`：是否只做本地预览。

飞书写入前请确认 `publish.dry_run=false`、目标文档 URL、表格 ID、机器人接收人和权限都正确。

## 每个脚本的职责

### `collection.py`

读取 `config.json` 中启用的数据源，采集指定日期的原始证据，写入 `raw.json`，再过滤 ACK、系统消息、闲聊和误归因内容，写入 `filtered.json`。

主要来源包括飞书日历、妙记、文档、指定群聊、本地 `todo.docx`、学习文档、本地 Excel 和 AI 使用记录。

### `summarize.py`

读取 `filtered.json`，构造日报提示词，调用 OpenAI 兼容 API 或自定义命令生成七段式日报。模型失败时会生成本地兜底草稿，避免流水线中断。

### `publish.py`

读取 `report.md` 和 `todos_pending.json`。默认试运行，只写本地预览；关闭试运行后才会写飞书文档、发送消息或回写多维表。

### `run_daily_report.py`

顺序执行 `collection.py`、`summarize.py` 和 `publish.py`。传 `--skip-publish` 时只采集和总结。

### `collect_ai_usage.py`

采集 Codex、OpenClaw、Claude Code、小龙虾导出目录，以及可选网页端 ChatGPT、豆包、Kimi、DeepSeek 使用记录。它只做采集、脱敏和轻量摘要，不负责最终写作。

### `collect_web_ai_usage.js`

当 Python Playwright 不可用或需要 Node 兜底时使用。它会复用独立浏览器用户数据目录，打开网页端 AI，等待手动登录，并按日期过滤会话。

## 周报用法

当前脚本原生是日报流水线；周报由智能体按 `SKILL.md` 汇总：

1. 收集本周 `outputs/*.md`、`runs/*/filtered.json` 和待办文件。
2. 按主题合并，不按日期堆流水账。
3. 输出到 `outputs/YYYY-WW周报.md`。

周报至少包含：

- 本周摘要
- 重点工作进展
- AI 工作与自动化
- 业务判断与知识沉淀
- 风险、问题与依赖
- 下周计划
- 待确认事项

## 质量原则

- 只写证据中出现的信息。
- 核心工作必须有“我的动作”。
- 会议纪要不能整段搬运。
- AI 推断待办只能进入待确认区。
- 证据不足时写“待确认”或“证据不足”。
- 周报要写结果和影响，不要把日报逐天拼接。
