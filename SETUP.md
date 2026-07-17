# auto-daily-report 分享版配置说明

这是一份已脱敏的日报技能模板。使用前请先复制到自己的 OpenClaw 技能目录，并根据个人环境修改 `config.json`。

## 1. 必改配置

在 `config.json` 中修改：

- `person_name`：你的姓名。
- `person_open_id`：你的飞书 open_id。用于判断群聊消息是不是你本人发出，避免把别人的“我”写成你的日报。
- `todo_file`：本地待办文件路径，默认是 `data\todo.docx`。
- `runs_dir`：运行产物目录，默认是 `runs`。
- `report_output_dir`：日报输出目录，默认是 `outputs`。
- `llm.base_url`、`llm.model`、`llm.api_key_env`：大模型服务配置。

## 2. 飞书数据源

默认启用：

- 日历/会议日程：`calendar_agenda`
- 妙记/会议纪要：`minutes`
- 编辑文档搜索：`docs`

固定群聊数据源默认关闭。若要采集指定群聊：

1. 将对应 `im_group_*` 的 `enabled` 改为 `true`。
2. 填入 `chat_name` 和 `chat_id`。
3. 将 `command` 改为：

```powershell
lark-cli im +chat-messages-list --as user --chat-id <CHAT_ID> --start {start_iso} --end {end_iso} --page-size 50 --order asc --json
```

## 3. 网页端 AI 使用记录

网页端 AI 配置在：

```text
local_sources.ai_tool_usage.sources
```

每个网页端建议单独设置浏览器用户数据目录 `profile_dir`，例如：

```json
"profile_dir": "browser_profiles\\chatgpt"
```

首次运行时保持 `headless=false`，脚本会打开浏览器让你手动登录。登录态会保存在对应的 `profile_dir` 用户数据目录中。

如果某个网页端 AI 的历史会话没有日期分组，脚本默认只抓倒排前 3 个会话。可通过 `undated_history_fallback_chats` 调整。

## 4. 发布到飞书文档

默认 `publish.dry_run=true`，不会真实写入飞书文档。

如需写入飞书文档或 Wiki：

1. 将 `publish.dry_run` 改为 `false`。
2. 将 `publish.daily_doc.enabled` 改为 `true`。
3. 在 `publish.daily_doc.url` 填入自己的飞书文档或 Wiki URL。

## 5. 常用命令

采集数据：

```powershell
python scripts\collection.py
```

生成日报：

```powershell
python scripts\summarize.py
```

一键运行：

```powershell
python scripts\run_daily_report.py
```

只生成本地日报、不发布：

```powershell
python scripts\run_daily_report.py --skip-publish
```

## 6. 分享前确认

分享给他人前，建议运行：

```powershell
rg -n "C:\\Users\\|ou_[a-z0-9]+|oc_[a-z0-9]+|你的公司域名|个人文档链接" .
```

确保没有残留个人路径、飞书 open_id、群 chat_id、私有文档链接或运行产物。
