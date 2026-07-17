---
name: auto-daily-report
description: 自动生成个人周报、日报汇总、工作痕迹汇总或周报 Markdown 时使用。适用于用户要求从飞书日历、妙记、群聊、文档、本地 todo.docx、AI 工具使用记录、已有日报和运行产物中归并一周工作，生成一个可复用的标准 Markdown 周报；没有飞书或真实发布环境时，必须在本地沙盒试运行，只用本地文件和可用证据生成周报草稿。
---

# 自动周报生成

本技能用于把一周内的工作证据汇总成一个 Markdown 周报。证据可以来自飞书、已有日报、本地待办、学习文档、AI 工具使用记录，或用户临时提供的材料。核心目标是：只基于证据，提炼“我的动作、结果、判断、风险、下周计划”，输出一个可直接复用的周报 Markdown 文件。

## 触发条件

用户提到以下任意意图时使用本技能：

- 生成周报、写周报、自动周报、周报助手
- 汇总本周工作、把日报汇总成周报、从工作痕迹生成周报
- 生成一个 Markdown 周报、整理本周 AI 使用记录
- 维护或调试本目录下的日报/周报自动化技能

如果用户明确要“日报”，也可以使用本技能中的日报采集脚本先生成单日证据，再由智能体汇总进周报。

## 当前目录约定

本技能目录包含：

```text
SKILL.md
config.json
SETUP.md
scripts/
```

常用脚本：

```text
scripts/collection.py          # 收集单日证据，输出 runs/YYYY-MM-DD/filtered.json
scripts/summarize.py           # 把单日证据总结为日报 Markdown
scripts/publish.py             # 试运行或发布日报
scripts/run_daily_report.py    # collection -> summarize -> publish
scripts/collect_ai_usage.py    # 收集 AI 工具使用记录
```

默认产物：

```text
runs/YYYY-MM-DD/raw.json
runs/YYYY-MM-DD/filtered.json
runs/YYYY-MM-DD/report.md
runs/YYYY-MM-DD/todos_pending.json
outputs/M.D日报.md
outputs/YYYY-WW周报.md
```

`outputs/YYYY-WW周报.md` 是周报建议输出路径；如果目录或文件不存在，智能体应创建它。

## 安全与环境规则

- 默认只做本地汇总和试运行。没有飞书、没有 lark-cli、没有 API key、没有真实文档权限时，不要要求用户必须配置飞书；继续用本地文件和已有证据生成 Markdown 草稿。
- `config.json` 中 `publish.dry_run` 默认为 `true`。只有用户明确要求发布，并且配置了文档、表格、机器人或命令，才运行真实发布。
- 飞书写入类操作前必须先确认目标和权限。不要假设拒绝授权能回滚写入。
- 待办必须区分“已确认”和“待确认”。AI 推断出的待办只能放入待确认区，不能直接回写多维表。
- 不要把会议纪要、聊天记录、AI 对话原文整段搬进周报。只提炼与本人动作、判断、交付、风险相关的内容。
- 证据不足时写“待确认”或“证据不足”，不要补剧情。

## 快速路径

### 只有本地材料或已有日报

当用户没有飞书环境，或只是要求“把文件汇总成 Markdown 周报”：

1. 搜索本周相关材料：

```bash
rg --files runs outputs data
```

2. 读取本周的 `filtered.json`、`report.md`、`outputs/*.md`、`todo.docx` 或用户指定文件。
3. 从证据中提炼周报，不运行发布脚本。
4. 写入 `outputs/YYYY-WW周报.md`。

### 有飞书和模型环境

对本周每个工作日运行单日流水线，再汇总周报：

```bash
python scripts/run_daily_report.py --date YYYY-MM-DD --skip-publish
```

必要时只运行采集：

```bash
python scripts/collection.py --date YYYY-MM-DD
```

必要时只运行总结：

```bash
python scripts/summarize.py --date YYYY-MM-DD
```

默认日期由 `config.json.default_date_mode` 决定；当前配置为 `yesterday`，所以不传 `--date` 会跑昨天。

### AI 使用记录

本地 AI 使用记录可单独采集：

```bash
python scripts/collect_ai_usage.py --date YYYY-MM-DD --json
```

网页端首次采集需要手动登录，且可能打开浏览器：

```bash
python scripts/collect_ai_usage.py --date YYYY-MM-DD --web
```

如果是在沙盒或无浏览器环境中，不要强行采集网页端；把该来源标为缺失或跳过。

## 周报生成流程

### 1. 确定周范围

优先采用用户指定范围，例如“本周”“上周”“2026-06-15 到 2026-06-19”。若用户只说“本周”，按本地时区 `config.json.timezone` 计算周一到周日；工作周通常汇总周一到周五。

输出中必须写清楚日期范围，例如：

```text
# 个人工作周报 | 2026-06-15 至 2026-06-19
```

### 2. 收集证据

按可用性从高到低读取：

- 已生成日报：`outputs/*.md`、`runs/YYYY-MM-DD/report.md`
- 结构化证据：`runs/YYYY-MM-DD/filtered.json`
- 待办：`runs/YYYY-MM-DD/todos_pending.json`、`data/todo.docx`
- 学习文档：`data/学习/*.docx`
- AI 使用记录：`runs/YYYY-MM-DD/ai_usage_summary.json`
- 飞书来源：日历、妙记、文档、指定群聊、AI 日报文档

如果需要读取 `.docx`，优先使用脚本内已有的 Word XML 解析逻辑，或使用合适的文档解析库；不要把 `.docx` 当纯文本。

### 3. 过滤与归因

保留这些内容：

- 本人推动、交付、协调、判断、排查、复盘、沉淀
- 明确由本人承担的后续动作
- 能进入周报复用的结论、方法、数据口径、自动化成果
- 与风险、阻塞、依赖、协作成本有关的信息

过滤这些内容：

- 纯 ACK，如“收到”“好的”“辛苦”“1”
- 表情、系统通知、权限卡片、无上下文闲聊
- 只证明“参加过会议”的日程
- 无法确认归属于本人的他人观点或他人交付
- 日报/周报自动生成物被再次喂回造成的重复内容

群聊消息只有在以下情况才进入证据：

- sender 是 `person_open_id`
- mentions 中包含 `person_open_id` 或 `person_name`
- 或者上下文能明确证明这是对本人动作的安排或反馈

### 4. 合并为周报

按主题合并，不按日期流水账堆叠。日报中的“核心工作事项”可作为周报候选，但要重写为周维度表达。

周报正文必须包含：

```markdown
# {姓名或个人}工作周报 | {开始日期} 至 {结束日期}

## 1. 本周摘要

## 2. 重点工作进展

## 3. AI 工作与自动化

## 4. 业务判断与知识沉淀

## 5. 风险、问题与依赖

## 6. 下周计划

## 7. 待确认事项
```

每条重点工作建议使用固定结构：

```markdown
### 事项标题

- 我的动作：
- 结果/影响：
- 证据来源：
- 周报价值评级：高/中/低，原因：
```

### 5. 写入 Markdown 文件

输出文件路径：

```text
outputs/YYYY-WW周报.md
```

如果用户指定文件名或位置，以用户指定为准。写文件后，告诉用户路径和是否有缺失来源。

## 日报脚本配置要点

`config.json` 中的关键字段：

- `timezone`：日期计算时区，当前为 `Asia/Shanghai`
- `person_name`：本人姓名，用于判断 @ 和归因
- `person_open_id`：飞书 open_id，用于过滤群聊中非本人消息
- `default_date_mode`：不传日期时的默认模式，当前为 `yesterday`
- `todo_file`：本地待办，默认 `data\todo.docx`
- `runs_dir`：运行产物目录，默认 `runs`
- `report_output_dir`：日报输出目录，默认 `outputs`
- `llm.base_url`、`llm.model`、`llm.api_key_env`：大模型配置
- `publish.dry_run`：默认 `true`，保持本地预览

飞书默认来源：

- `calendar_agenda`：日历和会议时间安排
- `minutes`：妙记和会议纪要
- `docs`：本人编辑或创建过的文档
- `im_group_*`：固定群聊，默认关闭，需要填 `chat_id` 后启用
- `ai_usage_doc`：飞书 AI 日报文档，默认关闭

本地默认来源：

- `local_sources.todo.docx`
- `local_sources.learning_docs`
- `local_sources.ai_tool_usage`

## 飞书命令注意事项

采集命令通常使用：

```bash
lark-cli calendar +agenda --as user --start {start_iso} --end {end_iso} --json
lark-cli minutes +search --as user --participant-ids me --start {date} --end {date} --json
lark-cli docs +search --as user --page-size 20 --json
lark-cli im +chat-messages-list --as user --chat-id <CHAT_ID> --start {start_iso} --end {end_iso} --page-size 50 --order asc --json
```

注意：

- 个人资源采集必须使用 `--as user`。
- IM 时间窗优先使用带本地时区的 ISO 字符串，例如 `2026-06-16T00:00:00+08:00`。
- 某些 lark-cli IM 接口可能要求 epoch 秒；若返回 0 条，检查 `config.json.collection.time_placeholders` 中的 `start_epoch` 和 `end_epoch`。
- 妙记搜索得到 `minute_token` 后，`collection.py` 会继续调用 `lark-cli vc +notes` 补充总结、待办、章节和逐字稿。

## 发布规则

默认不发布，只生成本地 Markdown。若用户明确要求发布：

1. 确认 `publish.dry_run=false`。
2. 确认 `publish.daily_doc.enabled=true` 且 `publish.daily_doc.url` 已配置。
3. 确认用户要求的是日报发布还是周报发布；当前脚本原生支持日报发布，周报发布需要使用用户提供的文档命令或手动追加 Markdown。
4. 发布前读取即将写入的 Markdown，检查没有隐私、token、错误归因和未确认待办误写。

日报发布脚本：

```bash
python scripts/publish.py --date YYYY-MM-DD
```

只生成本地日报、不发布：

```bash
python scripts/run_daily_report.py --date YYYY-MM-DD --skip-publish
```

## 质量标准

周报质量优先级：

1. 事实准确
2. “我的动作”清楚
3. 结果和影响可复用
4. 风险和下周计划具体
5. 不把待确认事项写成已完成
6. 表达简洁，避免日报流水账

写作口径：

- 用“推进、完成、梳理、排查、确认、沉淀、提出、判断、协调”等动作词。
- 少写“参加、了解、学习了”，除非能说明本人输出了结论或后续动作。
- AI 工具使用要写成工作成果，例如“用 Codex 整理日报技能并固化沙盒试运行流程”，不要罗列工具对话。
- 风险要写清“影响”和“建议”，不要只写问题名。

## 沙盒验证方式

没有飞书环境时，可以验证技能的本地可用性：

```bash
python scripts/run_daily_report.py --date YYYY-MM-DD --skip-publish
```

如果缺少飞书或大模型配置，脚本可能生成本地兜底草稿；这仍可用于检查目录、产物、试运行和 Markdown 写入链路。周报汇总时优先使用已有 `outputs/*.md`、`runs/*/filtered.json` 和用户提供材料。

完成后检查：

```bash
ls outputs
ls runs/YYYY-MM-DD
```

并确认周报 Markdown 至少包含日期范围、重点工作、AI 工作、风险、下周计划和待确认事项。
