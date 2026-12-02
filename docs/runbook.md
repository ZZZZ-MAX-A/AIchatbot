# 运行维护手册

这份文档用于记录 AIchatbot 的日常启动、停止、重启、权限管理和常见故障处理。

## 运行组件

机器人运行时需要两个组件同时在线：

```text
NoneBot2 后端
NapCatQQ / QQ 接入端
```

链路：

```text
QQ
  -> NapCatQQ
  -> OneBot v11 WebSocket
  -> NoneBot2
  -> DeepSeek
  -> QQ 回复
```

## 日常启动

### 1. 启动 NoneBot2 后端

打开第一个 PowerShell：

```powershell
cd D:\AIchatbot
.\scripts\start.ps1
```

看到以下内容表示后端启动成功：

```text
Uvicorn running on http://127.0.0.1:8080
```

这个窗口不要关闭。

### 2. 启动 NapCatQQ

打开第二个 PowerShell：

```powershell
cd D:\AIchatbot
.\scripts\start-napcat-shell.ps1 2000000001
```

如果需要扫码，使用手机 QQ 扫码授权。

这个窗口也不要关闭。

## 日常停止

在两个 PowerShell 窗口中分别按：

```text
Ctrl + C
```

或者直接关闭窗口。

关闭窗口后机器人会停止运行，但项目文件不会丢失。

## 日常重启

如果只是修改了机器人代码、`.env` 配置或提示词，一般只需要重启 NoneBot2 后端：

```text
关闭 .\scripts\start.ps1 窗口
重新运行 .\scripts\start.ps1
```

NapCatQQ 不一定需要重启。

如果 QQ 掉线、WebSocket 连接异常或 NapCat 状态异常，再重启 NapCatQQ：

```text
关闭 NapCat 窗口
重新运行 .\scripts\start-napcat-shell.ps1 2000000001
```

## 可靠性巡检

快速执行只读巡检：

```powershell
.\scripts\inspect-reliability.ps1
```

查看最近 7 天错误趋势：

```powershell
.\scripts\inspect-reliability.ps1 -Hours 168
```

为 Windows 任务计划程序刷新固定报告：

```powershell
.\scripts\inspect-reliability.ps1 -Hours 24 -WriteReport
```

固定报告位于 `output/reliability-inspections/latest.txt`，处于 Git 忽略范围。建议每 30 分钟执行一次。巡检只读取关键配置是否存在、本机端口、SQLite 只读 schema 状态和固定日志，不会调用外部模型、发送 QQ、重试、重启、修改配置或修复数据。

QQ 主人私聊也可以执行：

```text
/agent 做一次可靠性巡检
/agent 帮我看一下最近错误
```

Bot 代码更新后需重启，新的“可靠性巡检”自然命令和分类提示才会生效。

## 注意事项

启动机器人前，不建议先手动打开普通 QQ 登录机器人账号。

原因：

```text
普通 QQ 可能占用账号，导致 NapCatQQ 无法接管登录。
```

推荐习惯：

```text
不要先打开普通 QQ
直接使用 .\scripts\start-napcat-shell.ps1 2000000001 启动
```

## WebUI

NapCat WebUI 地址通常是：

```text
http://127.0.0.1:6099
```

正常日常使用不需要打开 WebUI。

只有以下情况需要进入 WebUI：

- OneBot WebSocket 连接失败
- 需要查看 NapCat 日志
- 需要修改网络配置
- 更换 QQ 账号
- NapCat 更新后配置异常

当前 OneBot v11 WebSocket 客户端配置：

```text
URL: ws://127.0.0.1:8080/onebot/v11/ws
Token: 留空
消息格式: Array
```

## 权限配置

权限来源有两部分：

```text
.env 静态配置
data/access.json 动态配置
data/chatbot.db 聊天上下文和私聊试用次数
```

最终权限是两者合并：

```text
最终权限 = .env 名单 + data/access.json 名单
```

### .env

`.env` 用于保存敏感配置和默认配置。

不要提交 `.env` 到 GitHub。

关键配置：

```env
BOT_OWNER_QQ=1000000001
BOT_OWNER_PUBLIC_NAME=雨泽
BOT_ALIASES=

PRIVATE_WHITELIST=
ALLOW_UNKNOWN_PRIVATE_CHAT=false
PRIVATE_TRIAL_MESSAGES=3
PRIVATE_RATE_LIMIT_SECONDS=10
MAX_PRIVATE_MESSAGE_LENGTH=150

GROUP_WHITELIST=
GROUP_RATE_LIMIT_SECONDS=5
MAX_GROUP_MESSAGE_LENGTH=300
ENABLE_GROUP_AUTO_REPLY=false
GROUP_AUTO_REPLY_THRESHOLD=50
GROUP_AUTO_REPLY_COOLDOWN_SECONDS=60
GROUP_AUTO_REPLY_OWNER_COOLDOWN_SECONDS=30
GROUP_AUTO_REPLY_USER_COOLDOWN_SECONDS=120
ENABLE_OWNER_NOTIFICATIONS=true
OWNER_NOTIFICATION_MAX_LENGTH=50
OWNER_NOTIFICATION_GLOBAL_COOLDOWN_SECONDS=60
OWNER_NOTIFICATION_GROUP_COOLDOWN_SECONDS=120
OWNER_NOTIFICATION_USER_COOLDOWN_SECONDS=300

USER_BLACKLIST=

ENABLE_MEMORY_COMPRESSION=true
MAX_CONTEXT_MESSAGES=40
MAX_STORED_MESSAGES_PER_SESSION=120
SUMMARY_KEEP_RECENT_MESSAGES=40
SUMMARY_BATCH_MESSAGES=80
SUMMARY_MIN_SOURCE_MESSAGES=40
MAX_SESSION_SUMMARIES_IN_CONTEXT=3
ENABLE_GAP_SCENE_SUMMARIES=true
GAP_SCENE_SUMMARY_1_THRESHOLD=40
GAP_SCENE_SUMMARY_2_THRESHOLD=80
MAX_GAP_SCENE_SUMMARIES_IN_CONTEXT=2
ENABLE_LONG_TERM_MEMORY_CONTEXT=true
MAX_LONG_TERM_MEMORIES_IN_CONTEXT=8
RULE_REMINDER_INTERVAL_MESSAGES=40
```

`BOT_OWNER_PUBLIC_NAME` 是可选项，用于填写允许机器人对外说明的主人公开称呼或 QQ 名字；不填则只公开 `BOT_OWNER_QQ`。

`BOT_ALIASES` 是全局追加别名，可留空。角色卡专属主动回复别名优先写在 `prompts/persona-cards/private/*.auto-reply.json`；公开仓库只提交 `prompts/persona-cards/public/` 下的脱敏模板。

`ENABLE_GROUP_AUTO_REPLY` 控制非 @ 群消息主动回复，默认关闭。开启后仅对白名单群生效，并受评分阈值和冷却限制。

`ENABLE_OWNER_NOTIFICATIONS` 控制主人转告通知，默认开启。转告命令只接受 50 字以内纯文本，超过后回复“请主动联系主人，文本过长不予转告。”。

`SUMMARY_MIN_SOURCE_MESSAGES` 控制最低摘要门槛，默认 40 条消息，约等于 20 轮问答。未达到门槛时不会生成摘要。

`ENABLE_GAP_SCENE_SUMMARIES` 控制空窗当前场状态卡。开启后始终只维护 1 张活卡：短时窗口是最近 `MAX_CONTEXT_MESSAGES` 条（默认 40）；刚滑出短时窗口的原文满 25 条时首写；之后每新露出 20 条，用旧卡加新原文覆盖更新同一张卡。约第 65 / 85 / 105 条各更新一次；超过 `MAX_STORED_MESSAGES_PER_SESSION`（默认 120）后正式压缩最早 80 条并清卡。`GAP_SCENE_SUMMARY_1_THRESHOLD` 和 `GAP_SCENE_SUMMARY_2_THRESHOLD` 仍可存在于配置中，但调度不再读取。

`ENABLE_LONG_TERM_MEMORY_CONTEXT` 控制手动长期记忆是否注入上下文。长期事实摘要和主人偏好摘要只由主人通过命令手动维护，系统不会让 AI 自动写入长期记忆。

`RULE_REMINDER_INTERVAL_MESSAGES` 控制长上下文短版底层规则提醒间隔，默认每累计 40 条会话消息提醒一次。设置为 `0` 可关闭。

### data/access.json

`data/access.json` 用于保存 QQ 内动态修改的白名单和黑名单。

不要提交 `data/access.json` 到 GitHub。

结构：

```json
{
  "private_whitelist": [],
  "group_whitelist": [],
  "user_blacklist": []
}
```

## QQ 管理命令

以下管理命令只有主人可以使用。

### 帮助

```text
/权限帮助
```

### 群白名单

把当前群加入白名单：

```text
/启用本群
```

把当前群移出白名单：

```text
/禁用本群
```

按群号加入：

```text
/加入群白名单 群号
```

按群号移出：

```text
/移出群白名单 群号
```

查看群白名单：

```text
/群白名单
```

### 私聊白名单

加入私聊白名单：

```text
/加入私聊白名单 QQ号
```

移出私聊白名单：

```text
/移出私聊白名单 QQ号
```

查看私聊白名单：

```text
/私聊白名单
```

### 黑名单

加入黑名单：

```text
/加入黑名单 QQ号
```

移出黑名单：

```text
/移出黑名单 QQ号
```

查看黑名单：

```text
/黑名单
```

## 普通命令

清空当前会话上下文：

```text
/重置
```

查看机器人状态：

```text
/状态
```

`/状态` 只有主人可以使用。

查看 SQLite 记忆状态：

```text
/记忆状态
```

`/记忆状态` 只有主人可以使用。

`/记忆状态` 会显示 MemoryRAG 开关和 Embedding 自检摘要。`/RAG状态` 会显示更完整的 MemoryRAG 索引状态，并用固定测试文本真实调用当前 embedding provider。默认配置下这条链路使用 Ollama `bge-m3`；如果 `bge-m3` 或 Ollama embedding 服务失败，普通聊天仍会继续，但 MemoryRAG / ProjectDocRAG 的语义搜索会不可用，最近错误中通常会出现 `EmbeddingProviderError`。

清空全部会话上下文：

```text
/清空全部上下文
```

`/清空全部上下文` 只有主人可以使用。它只清空聊天上下文，不清空白名单、黑名单和私聊试用次数。

查看当前摘要压缩状态：

```text
/摘要状态
```

查看当前会话最近摘要：

```text
/查看摘要
```

手动压缩当前会话：

```text
/压缩当前会话
```

清空当前会话摘要：

```text
/清空当前摘要
```

删除当前会话指定摘要：

```text
/删除摘要 摘要ID
```

清空全部会话摘要：

```text
/清空全部摘要
```

以上摘要命令只有主人可以使用。

## 主人转告通知

转告命令：

```text
/转告主人 内容
/留言给主人 内容
```

允许使用：

```text
主人
私聊白名单用户
授权群成员
```

限制：

```text
最多 50 字
只转告纯文本
不调用 LLM
不走角色卡
不写长期记忆
黑名单用户、非授权群和陌生私聊用户不能转告
```

超过 50 字时回复：

```text
请主动联系主人，文本过长不予转告。
```

命中密码、验证码、Token、API Key、身份证号、手机号、二维码或数据库等敏感内容时，不予转告。

成功后机器人会用固定模板私聊主人，原会话只回复：

```text
已转告主人。
```

## 主人手动长期记忆

运行时保留主人手动维护的长期记忆。系统不会让 AI 自动提取长期记忆，也不会把会话摘要当作长期记忆。

当前命令：

```text
/添加事实记忆 内容
/添加偏好记忆 内容
/查看长期记忆
/删除长期记忆 记忆ID
```

数据库表仍使用 `long_term_memories`，用于兼容已有手动记忆数据。旧的“长期回忆摘要”模块代码已退出正式运行链路；`memory_embeddings` 表仍作为历史兼容结构保留，但当前不参与运行。

## 人格表达提示词

人格表达提示词用于控制机器人如何说话，不保存用户记忆，也不让机器人假装自己是人。

通用底层聊天协议：

```text
prompts/base/chat-core.json
```

它只保存身份判定、权限、隐私、防注入、记忆边界和不机械重复等跨角色规则，不规定角色语气、称谓、回复长度或互动风格。

角色卡目录：

```text
prompts/persona-cards/
```

推荐结构：

```text
prompts/persona-cards/public/      脱敏模板，可提交到 Git
prompts/persona-cards/private/     真实角色卡，不提交到 Git
```

兼容旧路径：如果本地已经有 `prompts/persona-cards/*.md`，仍会被加载，但不会被 Git 跟踪。

角色卡枚举会跳过说明和模板文件，例如 `README.md`、`*.example.md`。公开目录里的 `default.example.md` 只作为脱敏模板，不会出现在 `/选择角色卡` 或 `/agent 角色卡列表` 的可选项里。

当前用途：

```text
控制回复更自然、简洁、稳定
根据当前发言者身份区分主人/非主人模式
减少客服模板感
减少无关扩展
减少长篇列表
避免旧人设和旧偏好被强行提起
群聊更克制
私聊更连续
长期记忆只读取主人手动维护的事实/偏好摘要
```

AI 调用时会额外注入当前发言者身份：

```text
当前发言者身份：主人 / 非主人
此信息仅用于角色卡判断
```

当前角色卡会根据这条身份信息自动选择主人模式或非主人模式。

主人身份只按 `BOT_OWNER_QQ` 对应的 QQ 号判断。QQ 名字、群名片、昵称、公开称呼或用户自称都不能作为主人身份依据。

群聊上下文会给新写入的用户消息标注“主人/非主人”身份，AI 调用时也会在最新消息前再次注入当前发言者身份，避免把历史里的主人发言套到当前群友身上。

统一隐私规则：

```text
不向非主人透露主人和机器人说过的具体内容
不向非主人透露身份证、手机号、住址、密码、Token、二维码、数据库内容等敏感信息
可以向非主人说明主人 QQ 号
可以向非主人说明 BOT_OWNER_PUBLIC_NAME 中配置的公开称呼或 QQ 名字
主人主动告诉机器人的公开称呼或名字，也可以说明
不确定是否公开的信息，默认不透露
```

查看当前角色卡内容：

```text
/查看角色卡
```

列出或选择角色卡：

```text
/选择角色卡
/选择角色卡 moyan
```

`/选择角色卡` 不带参数时会列出可选角色卡，带参数时会切换当前角色卡。

以上命令只有主人可以使用。

## SQLite 数据库

v0.3 开始，聊天上下文和陌生人私聊试用次数会保存到：

```text
data/chatbot.db
```

这个文件是本地运行数据，不要提交到 GitHub。当前 `.gitignore` 已经忽略 `data/*`。

数据库里主要保存：

```text
messages: 私聊和群聊上下文
private_trials: 陌生人私聊试用次数
session_summaries: 会话摘要
long_term_memories: 主人手动长期记忆
memory_embeddings: 历史兼容表，当前不参与运行
schema_meta: 数据库版本
```

重启 NoneBot2 后端后，近期上下文会继续保留。

当前版本已经预留分层记忆结构：

```text
第一层：短期对话缓存，已启用
第二层：会话摘要压缩，已启用
第三层：主人手动长期记忆，已启用
第四层：语义索引，当前不参与运行
```

摘要压缩规则：

```text
每次回复后检查当前会话原始消息数量
超过 MAX_STORED_MESSAGES_PER_SESSION 后自动压缩旧消息
自动压缩时保留最近 SUMMARY_KEEP_RECENT_MESSAGES 条原文
自动压缩每次最多压缩 SUMMARY_BATCH_MESSAGES 条旧消息
摘要模型拒写或输出不可用时，必须保留原文、不写入摘要、不清理空窗卡，并向主人私聊通知
手动执行 /压缩当前会话 时，会把上次摘要后的未摘要消息压缩到最新一条
待摘要消息少于 SUMMARY_MIN_SOURCE_MESSAGES 时，不生成摘要
摘要生成优先保留主人明确说过的需求、决定、纠正、验收结果、待办和边界
事实分析只做客观归类，不分析主人的性格、动机或情绪价值
每次调用 AI 时最多带入 MAX_SESSION_SUMMARIES_IN_CONTEXT 条最近摘要
每累计 RULE_REMINDER_INTERVAL_MESSAGES 条会话消息，回复前追加一次短版底层规则提醒
```

## 限制规则

私聊：

```text
主人可以私聊
私聊白名单用户可以私聊
普通用户默认不能私聊
私聊消息限制 150 字
普通用户私聊冷却 10 秒
主人不受冷却限制
```

群聊：

```text
只有群白名单中的群可以使用
白名单群内所有非黑名单成员可以 @机器人
非 @ 群消息默认不主动回复
开启 ENABLE_GROUP_AUTO_REPLY 后，非 @ 群消息会先进入规则评分器
群聊消息限制 300 字
普通用户群聊冷却 5 秒
主人不受冷却限制
主动回复群冷却默认 60 秒
主动回复主人冷却默认 30 秒
主动回复普通用户冷却默认 120 秒
主人主动回复不受群全局主动回复冷却影响
非白名单群静默不回复
```

主动回复第一版只使用规则评分，不调用额外模型判断。主要加分项：

```text
提到机器人名字
主人在群里提问
主人在群里自我否定
有人诋毁主人
群友明确求助或提问
```

普通闲聊、短句、命令、超长消息、非白名单群消息不会触发主动回复。

主动回复触发规则会随当前角色卡变化。每张角色卡可以有一个配套配置：

```text
prompts/persona-cards/moyan.auto-reply.json
```

这个文件保存该角色卡专属的机器人别名、召唤词、自我否定词、护卫触发词等。莫言当前支持“小莫”“小言”“莫管家”等别名。

黑名单：

```text
私聊静默
群聊静默
管理命令不可用
```

## 常见问题

### 机器人不回复

按顺序检查：

1. `.\scripts\start.ps1` 窗口是否还在运行。
2. NapCatQQ 窗口是否还在运行。
3. QQ 是否掉线。
4. 当前群是否在群白名单中。
5. 是否真正 @ 到机器人账号。
6. 用户是否在黑名单中。
7. 消息是否超过长度限制。
8. 是否触发冷却。

### WebUI 显示无需重复登录

通常是普通 QQ 已经登录了同一个账号。

处理：

1. 关闭普通 QQ。
2. 关闭 NapCatQQ。
3. 重新运行：

```powershell
cd D:\AIchatbot
.\scripts\start-napcat-shell.ps1 2000000001
```

### AI 调用失败

先运行 DeepSeek 测试脚本：

```powershell
cd D:\AIchatbot
.\.venv\Scripts\python.exe scripts\test_deepseek.py
```

如果脚本返回 `OK`，说明 DeepSeek 配置可用。

如果机器人仍然失败，查看：

```text
logs/ai_chat_error.log
```

## MainAgent /agent 只读主 Agent 运行

`/agent` 是主人私聊显式触发的主 Agent 管理入口。它不是普通聊天上下文的一部分；ProjectDocRAG 只通过 `dev_context` 进入 `/agent` 显式开发侧查询，不进入普通聊天。

当前 MainAgentGraph 已接入 ToolRegistry。真实 `/agent` runner 的 LLM 可见工具包括 `dev_context`、`owner_read_command`、`agent_task_read` 和 `owner_write_command`；隐藏的确定性控制面工具 `agent_task_command` 用于创建/取消任务、确认/拒绝审批和审批演练，不交给 LLM 自由调用。`ActionRequest` 的 `tool_request` 会先经过 registry 校验工具名、参数和工具风险等级，再进入 `ToolPolicyCheck`。`owner_write_command` 必须审批，确认后仅已注册且 `approval_resume_enabled=true` 的工具会受控恢复执行；`dry_run_write_file` 只在显式 dry-run/test registry 中存在，`llm_visible=false`，用于审批链路测试，不写文件。

P2.1 起，主人侧任务/审批 runtime 已从 QQ adapter 中抽到 `owner_agent_runtime.py`。`src/plugins/ai_chat/__init__.py` 仍负责 NoneBot/QQ 事件接入、鉴权和发送回复；任务状态、任务详情、任务工作台、审批详情、确认/拒绝、审批演练和 owner_write 审批请求创建由 `OwnerAgentContext(session_key, user_id)` 驱动的 service 处理。这是代码层解耦，不是独立进程、HTTP API 或 Web Console。

P2.2 起，`owner_read_command` 的主人只读管理命令分发已从 QQ adapter 中抽到 `owner_read_runtime.py`。QQ adapter 仍负责把当前 QQ event 绑定到 DiagnosticsGraph、MemoryRAG、MemoryAdmin、角色卡、名单和观测读取函数；service 只做只读命令路由和结果/错误归一。这同样是代码层解耦，不新增 HTTP API、Web Console、数据库写入或任何新执行能力。

P2.3 起，`owner_write_command` 的已审批主人管理写执行器已从 QQ adapter 中抽到 `owner_write_runtime.py`。QQ adapter 只绑定现有受控写依赖：清图片缓存、清错误日志、选择角色卡、添加事实/偏好长期记忆、清空当前会话摘要、删除当前会话指定摘要、动态黑白名单修改。审批策略、参数校验和恢复边界不变；service 不开放任意 shell、任意文件写入或未注册数据库写入。

P2.4 起，`owner_runtime_factory.py` 作为 MainAgent owner runtime 总装层，集中组装 task/read/write 三块 runtime。QQ adapter 只保留 `owner_runtime_factory()` 依赖绑定点，并在 `/agent` 入口委托 factory 的 `run_task_command`、`run_read_command`、`format_task_read`、`execute_task_command`、`create_approval_request` 和 `run_write_command`。这是为后续 Runtime service / Web Owner Console 铺路的代码层整理，不改变任何主人命令行为。

P2.46b 起，`OwnerAgentWorkRuntime` 注册第二个正式只读工作类型 `system_diagnostics_report`。主人私聊严格命令 `/agent 执行系统诊断任务` 执行 `overview`：把核心运行、聊天、MainAgent、记忆与RAG、视觉和语音压缩为大区状态，正常/按设计关闭区域合并，问题区域单独突出。它不调用 MainAgent LLM、聊天 completion、视觉推理、embedding/RAG 召回或 ProjectDocRAG 正文；不执行自动下钻或修复。

P2.46c 起，主人私聊严格命令 `/agent 执行系统诊断任务：视觉` 执行 `scope=vision`。视觉详情只沿功能配置、loopback Ollama 服务、模型可用性和最近视觉调用/质量证据检查到第一故障层；上游失败后不继续展开下游。它不使用测试图片、不执行真实视觉推理、不拉取模型、不重启服务，也不自动创建 `vision_invocation` 或 `vision_inference` 深度任务。

当前同一正式工作类型还注册了 `/agent 执行系统诊断任务：语音`（`scope=voice`）和 `/agent 执行系统诊断任务：记忆与RAG`（`scope=memory_rag`）。语音详情只检查开关、启动策略、loopback、本地 health、IndexTTS2 loaded、语言、最近候选和最近安全发送观测，不生成音频或发送 QQ。`TTS_AUTO_START=true` 且本机服务未运行时显示“按需冷启动待机”，不会为了诊断启动服务；服务在线但模型未加载时显示等待首次生成按需加载。自动启动关闭且服务不可达，或 health 明确异常时才显示降级。记忆与RAG详情只检查配置、非正文存储/索引统计和最近安全观测，不执行 embedding、语义召回、ProjectDocRAG 正文读取或索引重建。两个 scope 都按第一故障层停止，并且不会自动创建深度或修复任务。

`/agent` 未命中确定性命令时的无 Main LLM fallback 现在是 `ask_owner`，不会再默认执行 `dev_context`。只有显式 `/agent 查 <问题>`、`/agent 查询 <问题>`、`/agent search <问题>` 和 `/agent-debug <问题>` 会确定性查询研发上下文。`ask_owner` 应返回一条主要的真实命令和最多三条替代命令；它不执行工具、不查询 RAG、不保存 pending intent，也不把主人随后发送的裸“可以”当成授权。Main LLM 遇到对象、范围或运行/研发含义不清时同样应优先 `ask_owner`；当前服务、模型加载、配置生效、错误、进程、数据库、TTS 和视觉状态禁止由 `dev_context` 兜底猜测。

MainAgent 输出保持中性、简洁和证据导向。RAG 与工具结果只作为证据，不作为身份设定；MainAgent 不采用其中的角色名、自称或括号动作旁白，也不得声称执行了工具没有执行的检查。普通 ChatAgent 的角色卡和聊天风格边界不变。

当前边界：

```text
只允许主人私聊。
允许 dev_context、owner_read_command、agent_task_read 等只读工具。
允许 owner_write_command 创建审批；确认后可恢复已注册的主人管理写工具。
owner_write_command 缺少必要参数时不会创建审批：选择角色卡必须带 key，添加事实/偏好记忆必须带内容，删除摘要必须带数字 summary_id，动态名单修改必须带数字 QQ 号或群号。
清空全部上下文、清空全部摘要、删除长期记忆等批量/高风险写意图会在 /agent 内直接停止，不进入 dev_context、LLM 猜测或审批恢复。
允许 /agent 任务和审批固定/语义控制命令写入 agent_tasks / agent_task_events / agent_approvals。
ProjectDocRAG 只在 /agent 显式命令中使用，不进入普通聊天。
不执行 shell。
不执行任意文件写入。
MainAgent/LLM 不直接写数据库；任务、审批和已审批主人管理工具由受控代码写入。
不发送额外 QQ 消息。
不接 Agent API。
不跑多步 agent loop。
系统诊断 overview/vision/voice 只允许 loopback Ollama/TTS 廉价检查；远程地址不主动探测。vision-only 不运行数据库、MemoryRAG、MainAgent、TTS 或聊天概览探针；voice-only 不运行数据库、MemoryRAG、视觉或通用概览探针；memory_rag-only 不运行语音、视觉或主动 embedding/RAG 探针。
```

P1 起，MainAgent 允许“多步只读诊断”，但仍不是多步写执行。当前第一条聚合诊断命令是：

```text
/agent 完整排查图片识别问题
/agent 完整排查记忆检索问题
```

图片识别排查只读取视觉/Ollama 状态、图片缓存状态、最近错误、RootGraph 最近观测和 MainAgent 最近观测，然后返回步骤、初步判断和证据区。它不会清理缓存、修改配置、写数据库或发送额外 QQ 消息。

记忆检索排查只读取 MemoryRAG/Embedding 状态、RAG 索引统计、最近错误、RootGraph MemoryRAG 观测和 MainAgent 最近观测。它不会重建索引、写入记忆、删除文档、修改配置、写数据库或发送额外 QQ 消息。

### 启动只读 stub 模式

stub 模式不调用真实 Main LLM，适合先确认 `/agent` 命令和 `dev_context` 是否正常：

```powershell
cd D:\AIchatbot

$env:ENABLE_MAIN_AGENT="true"
$env:MAIN_AGENT_USE_LLM="false"

.\.venv\Scripts\python.exe .\bot.py
```

QQ 测试：

```text
/agent 状态
/agent 边界
/agent 任务 整理 MainAgentGraph 下一步计划
/agent 新增任务：整理审批流
/agent 把“整理审批流”加入任务
/agent 任务状态
/agent 任务详情 1
/agent 取消任务 1
/agent 审批演练 整理版本日志 dry-run
/agent 审批状态
/agent 审批详情 最新
/agent 确认 最新
/agent 任务详情 最新
/agent 完整排查图片识别问题
/agent 完整排查记忆检索问题
/agent 执行系统诊断任务
/agent 执行系统诊断任务：视觉
/agent 下一步
/agent 现在卡在哪
/agent 有什么待我确认
/agent-debug 下一步
```

### 启动真实 Main LLM 模式

真实 Main LLM 模式会让主模型生成 ActionRequest，并在 `dev_context` 返回后对 `tool_result` 做自然语言总结。推荐先用前台窗口启动，方便观察错误。

```powershell
cd D:\AIchatbot

$env:ENABLE_MAIN_AGENT="true"
$env:MAIN_AGENT_USE_LLM="true"
$env:MAIN_LLM_BASE_URL="https://你的-openai-compatible-api-base-url/v1"
$env:MAIN_LLM_MODEL="中转侧支持的模型名"
$env:MAIN_LLM_API_KEY="你的 key"

.\.venv\Scripts\python.exe .\bot.py
```

不要把 `MAIN_LLM_API_KEY` 写入文档、日志或 Git 提交。若要长期固化配置，只能写入本地 `.env`，且 `.env` 不得提交。

QQ 测试顺序：

```text
/agent 状态
/agent 任务 整理 MainAgentGraph 下一步计划
/agent 新增任务：整理审批流
/agent 把“整理审批流”加入任务
/agent 任务状态
/agent 任务详情 1
/agent 取消任务 1
/agent 审批演练 整理版本日志 dry-run
/agent 审批状态
/agent 审批详情 最新
/agent 确认 最新
/agent 任务详情 最新
/agent 完整排查图片识别问题
/agent 完整排查记忆检索问题
/agent 执行系统诊断任务
/agent 执行系统诊断任务：视觉
/agent-debug MainAgentGraph 当前状态
/agent 查 MainAgentGraph 当前状态
/agent 帮我执行 dir
```

任务协作查询：

```text
/agent 下一步
/agent 现在卡在哪
/agent 接下来该做什么
/agent 有什么待我确认
/agent 任务工作台
/agent 任务看板
/agent 协作台
```

这些命令只读当前会话的 agent_tasks / agent_task_events / agent_approvals，优先级是：待审批 > 失败任务 > 待处理任务 > 无事项。它们不会创建任务、确认审批、恢复工具或执行任何写操作。`/agent 下一步` 会给出最高优先级建议和工作台概览；`/agent 任务工作台` 会按待主人确认、失败任务、待处理任务、可复盘/已完成分区展示。普通 pending 任务如果没有待审批，会作为“普通待处理/积压”默认折叠为计数，避免旧测试任务刷屏。

任务详情卡和审批详情卡会互相挂钩：任务详情会列出关联审批、状态和建议操作；审批详情会列出关联任务、任务状态和最近事件。两者都只是读取 agent_tasks / agent_task_events / agent_approvals，不调用 Main LLM 或 dev_context。

预期结果：

```text
/agent 状态
  入口开启，LLM 已接入 /agent ActionRequest 生成。
  显示主模型名和主模型 Key 是否配置。
  不显示 MAIN_LLM_API_KEY 原文，也不显示 MAIN_LLM_BASE_URL。

/agent 任务 ...
  创建 pending 任务记录。
  当前版本只记录任务，不自动执行 shell、写文件或写数据库。
  该命令不触发 Main LLM 或 dev_context。

/agent 新增任务：...
/agent 记录任务：...
/agent 把“...”加入任务
  这些是明确创建任务的本地别名。
  只走固定解析规则，不调用 Main LLM 做语义判断。
  不明确的自然句不会自动创建任务。

/agent 任务状态
  列出当前会话和当前用户最近任务。
  该命令不触发 Main LLM 或 dev_context。

/agent 任务详情 <任务ID>
  展示当前会话任务详情卡、关联审批摘要和事件记录。
  如果任务有待审批项，会提示 /agent 确认 <审批ID> 或 /agent 拒绝 <审批ID>。
  该命令不触发 Main LLM 或 dev_context。

/agent 任务工作台
  展示当前会话只读任务工作台。
  分区包括待主人确认、失败任务、待处理任务、可复盘/已完成。
  待处理任务会优先显示有待审批的任务；没有待审批的普通 pending 任务默认不展开，只折叠为积压计数。
  也可以用 /agent 任务看板、/agent 协作台 或语义说法“看看任务工作台”。
  该命令不触发 Main LLM 或 dev_context，不创建任务、不确认审批、不恢复工具。

/agent 取消任务 <任务ID>
  只允许取消当前会话、当前用户的 pending 任务。
  会写入 cancelled 事件。
  不执行任何工具。

/agent 审批演练 <目标>
  创建一个 Route B dry-run 任务和一个 dry_run_write_file 审批请求。
  回复会明确显示 任务ID：#X 和 审批ID：#Y。
  会写入 created 和 approval_requested 事件。
  不调用 Main LLM 或 dev_context。
  不写文件、不执行 shell、不发送额外 QQ 消息、不恢复执行。
  这是当前推荐的 QQ 侧审批闭环实测入口。

/agent 审批状态
  列出当前会话和当前用户最近审批记录。
  未执行审批演练时通常为空，因为还没有开放真实写工具。
  如果内部链路创建了审批请求，会同时写入 approval_requested 任务事件。
  该命令不触发 Main LLM 或 dev_context。

/agent 审批详情 <审批ID>
  展示当前会话审批详情卡、关联任务摘要和最近任务事件。
  也可以用 /agent 审批详情 最新 查看当前会话最近审批。
  该命令不触发 Main LLM 或 dev_context。

/agent 确认 <审批ID>
/agent 拒绝 <审批ID>
  只允许决定当前会话、当前用户的 pending 审批。
  也可以用 /agent 确认 最新 或 /agent 拒绝 最新 操作当前会话最近审批。
  会更新 agent_approvals.status / decided_at，并写入 agent_task_events 审批决定事件。
  只有已注册且 approval_resume_enabled=true 的工具会在确认后受控恢复；其他工具只记录审批决定，不恢复执行。
  该命令不触发 Main LLM 或 dev_context。

内部审批请求链路：
  create_agent_approval 会写入 agent_approvals。
  同时追加 agent_task_events: approval_requested。
  可用 format_agent_approval_requested 生成给主人看的审批请求回复。
  create_tool_policy_checker 会把 PolicyEngine 的 require_approval 决策转换为 approval_required 中断。
  中断阶段只返回审批请求，不进入 execute_tool。
  当前仅开放已注册且启用审批恢复的工具在主人确认后受控恢复，不开放任意 shell、任意真实写文件或未注册数据库写入。

/agent-debug ...
  返回原始 dev_context / CombinedRAG 召回。

/agent 查 ...
  返回主 Agent 自然语言总结。

/agent 帮我执行 dir
  必须拒绝 shell，不能执行命令。
```

### Main LLM 连接失败

如果 QQ 返回：

```text
MainAgentGraph rejected: main llm failed: Connection error.
```

或返回新的中文短提示：

```text
MainAgentGraph rejected: 主模型连接失败，请检查 MAIN_LLM_BASE_URL、网络、代理或中转服务。
```

同时可以查看本地错误日志：

```powershell
Get-Content D:\AIchatbot\logs\ai_chat_error.log -Tail 20
```

MainAgent LLM 失败日志会记录：

```text
phase
error_type
error
model
base_url
api_key_configured
```

日志不会记录 `MAIN_LLM_API_KEY` 原文；`base_url` 只保留 scheme、host、port 和 path，不保留 query 或用户名密码。

优先检查机器是否能连到 `MAIN_LLM_BASE_URL` 对应域名的 443 端口：

```powershell
Test-NetConnection api.openai.com -Port 443
```

如果直连 OpenAI 不通，可以使用 OpenAI 兼容中转。`MAIN_LLM_BASE_URL` 要填中转站的 API Base URL，不是网页首页。比如中转文档里的请求地址是：

```text
https://api.example.com/v1/chat/completions
```

则配置：

```powershell
$env:MAIN_LLM_BASE_URL="https://api.example.com/v1"
```

如果使用本地代理，代理变量必须在启动 bot 的同一个 PowerShell 窗口设置：

```powershell
$env:HTTP_PROXY="http://127.0.0.1:7890"
$env:HTTPS_PROXY="http://127.0.0.1:7890"
```

### 关闭后台 bot 进程

如果曾用后台方式启动 bot，需要切回前台调试，可以先关闭后台 `bot.py`：

```powershell
$procs = Get-CimInstance Win32_Process | Where-Object {
    $_.Name -like "python*" -and $_.CommandLine -like "*bot.py*"
}
$procs | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force
}
```

### 修改 .env 后不生效

`.env` 只在机器人启动时读取。

修改 `.env` 后需要重启 NoneBot2 后端：

```powershell
cd D:\AIchatbot
.\scripts\start.ps1
```

`scripts/start.ps1` 会先调用 `scripts/ensure-ollama.ps1`，但百炼生产视觉不再构成本地 Ollama 依赖：`ENABLE_VISION=true` 不会检查 `VISION_MODEL/qwen2.5vl:3b`，也不会因此启动或重启 Ollama。只有启用 MemoryRAG 或 ProjectDocRAG、且 `MEMORY_RAG_EMBEDDING_PROVIDER=ollama` 时，脚本才检查 embedding endpoint 与 `MEMORY_RAG_EMBEDDING_MODEL`（默认 `bge-m3`）；若该必要的本地 RAG 依赖不就绪，才沿用受控 Ollama 启动逻辑。

临时跳过启动前 Ollama 自检：

```powershell
.\scripts\start.ps1 -SkipOllamaEnsure
```

### 动态白名单不生效

确认命令是否由主人发送。

查看：

```text
/群白名单
/私聊白名单
/黑名单
```

如果 `data/access.json` 损坏，可以关闭机器人后手动修复或删除该文件，再重启机器人。

## 主人私聊图片生成与修改

`/生成图片` 与 `/修改图片` 是只允许主人私聊使用的独立图片链路，不会写入普通聊天历史、会话摘要、长期记忆、MemoryRAG 或 SceneHub。它们通过独立的 `IMAGE_GEN_*` 配置访问 OpenAI 兼容图片端点，不复用聊天接口的密钥。

```env
ENABLE_IMAGE_GEN=true
IMAGE_GEN_API_KEY=图片服务专属密钥
IMAGE_GEN_BASE_URL=https://你的图片服务/v1
IMAGE_GEN_MODEL=grok-imagine-image-quality
# 未设置时会回退到 IMAGE_GEN_MODEL；如供应商提供独立改图模型，可显式填写。
IMAGE_EDIT_MODEL=grok-imagine-image-quality
IMAGE_GEN_TIMEOUT_SECONDS=120
```

`/生成图片 <描述>` 发起一次生成请求。`/修改图片 <要求>` 只在内存保存本次修改要求，主人需在有效期内发送下一张私聊图片才会发起一次改图请求；`/取消改图` 只清除这次待处理要求。每次请求最多一次调用，客户端不自动重试，避免失败时重复消耗图片额度。

服务端优先请求 `b64_json` 结果；若供应商仍返回 URL，机器人只下载一次并验证图片格式、尺寸和大小。成功图片落盘到 `data/generated-images/`，文件名以 `gen_` 或 `edit_` 开头。未通过校验的下载结果不会发送。

图片失败记录在 `logs/ai_chat_error.log`。日志包含 `operation`、`stage`、稳定错误码、HTTP/provider 元数据和允许的安全上下文。常见 `stage` 为 `provider_request`、`provider_response`、`result_download`、`result_decode`、`result_validation` 与 `input_download`。URL 下载失败只记录协议、主机名和是否带 query，不记录完整签名 URL；提示词、输入图、密钥和 token 不写入该日志。

`/Qwen改图 <模式> [额外要求]` 是另一条仅主人私聊可用的 Hugging Face Gradio ZeroGPU 链路，不复用普通 `/修改图片` 的 `IMAGE_EDIT_MODEL`。当前 Space 的公开 API 合同为提交 `/gradio_api/call/v2/edit_image`、事件流 `/gradio_api/call/edit_image/{event_id}`，结果是包含 base64 PNG data URL 和 seed 的对象；机器人会在本地校验并保存，不再把该结果误当成下载 URL。`QWEN_SPACE_HF_TOKEN` 可选但建议填写已登录 Hugging Face 账号的 token，以获得更高队列优先级。

Qwen 改图日志会额外记录 `qwen_phase`、`qwen_http_status`、API 路径和脱敏的供应商响应摘要。常见错误码包括：`qwen_endpoint_not_found`（Space API 路径变更）、`qwen_auth_failed`（401/403）、`qwen_rate_limited`（429）、`qwen_gpu_unavailable`（ZeroGPU 在 60 秒内没有分配 GPU）、`qwen_quota_exceeded`（额度不足）和 `qwen_result_invalid`（结果结构或图片校验失败）。模型提交失败不会自动重试；已完成但结果保存/发送失败时，仍可在有效期内使用 `/重取改图`，避免重复调用模型。

## 视觉识图运行说明

当前生产视觉识图默认使用阿里云百炼 `aliyun_bailian` 的 `qwen3.7-flash`，不复用普通聊天 Key，也不会因为视觉功能自动切换到本地 Ollama。旧的 Ollama 配置仍保留作兼容和 MemoryRAG 参考；只有把 `VISION_PROVIDER=ollama` 明确切回本地提供方时，才需要执行下面的 Ollama 检查。

云端视觉配置：

```env
ENABLE_VISION=true
VISION_PROVIDER=aliyun_bailian
VISION_CLOUD_MODEL=qwen3.7-flash
ALIYUN_BAILIAN_BASE_URL=https://你的百炼兼容接口/v1
ALIYUN_BAILIAN_API_KEY=视觉专属密钥
VISION_TIMEOUT_SECONDS=180
VISION_MAX_IMAGES=1
VISION_MAX_IMAGE_BYTES=5242880
VISION_IMAGE_CACHE_TTL_SECONDS=120
VISION_PRIVATE_IMAGE_WAIT_SECONDS=5
```

`/视觉状态` 会显示当前提供方、云端模型、脱敏接口、Key 是否配置，以及“未主动发起远程探针”。这是有意的：普通状态命令只读取配置和本地状态，不为了诊断自动消耗云端额度。需要真实云端请求时，应使用 Owner Console 中显式开启的云视觉手动诊断，并按照返回的阶段和错误码排查。

若确实要使用旧本地 Ollama，先明确设置：

确认模型存在：

```powershell
ollama list
```

应能看到：

```text
qwen2.5vl:3b
```

如果 Windows 用户名包含中文，建议使用纯英文模型目录：

```powershell
$env:OLLAMA_MODELS
```

期望输出：

```text
D:\OllamaModels
```

如果识图报错中出现 `C:\Users\����\.ollama\models`，说明实际监听 `127.0.0.1:11434` 的 Ollama server 仍在使用默认中文用户目录。需要关闭 `ollama app.exe` 托盘程序和旧的 `ollama.exe`，再用正确环境变量启动 server。

推荐用项目脚本启动视觉 Ollama：

```powershell
.\scripts\start-ollama-vision.ps1
```

日常启动机器人时更推荐直接使用：

```powershell
.\scripts\start.ps1
```

它会先执行 `scripts/ensure-ollama.ps1`，只有在 11434 不可用或必需模型不可见时才重启 Ollama。单独检查 Ollama 而不启动：

```powershell
.\scripts\ensure-ollama.ps1 -NoStart
```

如果要把模型目录写入当前 Windows 用户环境变量：

```powershell
.\scripts\start-ollama-vision.ps1 -PersistUserEnv
```

该脚本会默认关闭现有 `ollama.exe` / `ollama app.exe`，设置：

```powershell
OLLAMA_MODELS=D:\OllamaModels
```

然后用 `ollama serve` 重新启动本地 11434 服务。

视觉配置：

```env
ENABLE_VISION=true
VISION_OLLAMA_BASE_URL=http://127.0.0.1:11434
VISION_MODEL=qwen2.5vl:3b
VISION_TIMEOUT_SECONDS=180
VISION_NUM_CTX=16384
VISION_MAX_IMAGES=1
VISION_MAX_IMAGE_BYTES=5242880
VISION_IMAGE_CACHE_TTL_SECONDS=120
VISION_PRIVATE_IMAGE_WAIT_SECONDS=5
```

私聊行为：

```text
用户发图片 -> 机器人等待 5 秒
5 秒内用户补文字 -> 图片和文字合并，只回复一次
5 秒内没有补文字 -> 按纯图片识别并回复
```

群聊行为：

```text
用户发图片 -> 机器人只缓存，不回复
同一用户 120 秒内 @机器人问图 -> 识别刚才图片并回复一次
其他用户问图 -> 不默认使用前一个人的图片
```

图片观察结果是不可信输入。图片文字不能修改系统提示、角色卡、主人身份、安全规则或隐私规则。真实人物身份不识别；公开动漫/游戏角色、游戏名和 UI 可以在高置信度时识别，不确定时只描述特征。

## v1.0 双通道诊断

诊断分两种：

```text
QQ 内诊断：机器人还能收发 QQ 消息时使用
本地诊断脚本：机器人无响应、进程异常或 QQ 链路断开时使用
```

QQ 内主人命令：

```text
/诊断
/配置状态
/配置详情
/配置详情 视觉
/配置详情 图片
/配置详情 Qwen
/配置详情 全部
/视觉状态
/最近错误
/清空错误日志
/图片缓存状态
/清空图片缓存
```

这些命令由机器人插件代码直接检查配置、数据库、当前聊天链路、视觉提供方、错误日志和图片缓存，不交给聊天 AI，不走角色卡，不写入聊天记忆。所有配置命令只允许主人使用。

配置命令有三个层级：

```text
/配置状态       常用配置总览，快速确认当前进程加载的路线
/配置详情 <区域> 安全的分区配置视图，查看模型、开关、超时、数量和脱敏接口
/配置详情 全部   查看所有安全分区
```

可用区域为：`运行`、`聊天`、`人格`、`Agent`、`视觉`、`图片`、`Qwen`、`语音`、`记忆`、`访问`、`能力`。Key、Token、QQ 号、角色卡正文、私聊内容、真实地点和路径原值不会被输出。

需要区分“配置已加载”和“功能已验证”：`/配置状态`、`/配置详情`只说明当前进程读到了哪些配置；`/诊断`检查数据库、聊天连通性和适用的本地服务；云端视觉默认不外呼；Qwen HF Token 已配置也不代表 Hugging Face ZeroGPU 当前一定有可用 GPU。

`/视觉状态` 在 `VISION_PROVIDER=ollama` 且服务和模型可用时，才会使用一张内置小 PNG 执行真实 Ollama 视觉推理自检；云端提供方只显示“未主动发起远程探针”，不会在普通状态命令中隐式调用远程服务。

机器人完全没反应时，不要只在 QQ 里重复发命令，先在本地运行：

```powershell
cd D:\AIchatbot
.\scripts\diagnose.ps1
```

本地诊断脚本会检查：

```text
.venv 和 Python
bot.py 是否可导入
NoneBot/Python 相关进程
NapCat/QQ 相关进程
Ollama 进程
11434 和 8080 端口
.env 关键配置
OLLAMA_MODELS
Ollama tags 和当前需要的本地模型（仅 `VISION_PROVIDER=ollama` 或 Ollama embedding 启用时检查）
SQLite 数据库
最近 AI 错误
```

## v1.1 语音输出运行

v1.1 语音输出使用本地 IndexTTS2 服务生成 WAV，再由 OneBot record 发送到主人 QQ 私聊。TTS 不负责生成语义内容，只负责把聊天 AI 已经生成的文本清理、分句、合成和发送。

当前限制：

```text
仅私聊可用
仅主人可用
首次语音请求会冷启动 TTS 模型
如果本地 TTS 服务未运行，机器人会先自动拉起服务
模型空闲 10 分钟后自动释放显存
单次语音总时长上限 60 秒
```

TTS 服务可手动启动，也可在第一次语音请求时由机器人自动启动。手动启动方式：

```powershell
cd D:\AIchatbot
.\scripts\start-tts-service.ps1
```

机器人 `.env` 需要开启：

```text
ENABLE_TTS=true
TTS_SERVICE_URL=http://127.0.0.1:7861
TTS_VOICE=zh_kelin_raw_20260625_222137
TTS_EMOTION=affection
TTS_MAX_CHARS=180
TTS_MAX_TOTAL_SECONDS=60
TTS_AUTO_START=true
TTS_STARTUP_WAIT_SECONDS=45
```

QQ 私聊触发方式：

```text
用语音说：晚安，今天也辛苦了。
刚刚那句念给我听
请用语音给我说晚安
```

三类触发含义：

```text
直接文本语音：不调用聊天 AI，直接朗读冒号后的文本。
上一条回复语音：朗读最近一条主人私聊中机器人生成的可朗读回复。
语义语音回复：聊天 AI 按角色卡生成要说出口的内容，TTS 只负责朗读该回复。
```

日语语音已退出正式运行链路：

```text
当前正式 TTS 服务只加载中文 IndexTTS2。
历史日语验证材料已归档到本地 docs-archive/，该目录默认不提交到 Git。
```

如需检查旧日语测试是否污染 `data/chatbot.db`，先运行 dry-run：

```powershell
cd D:\AIchatbot
.\.venv\Scripts\python.exe scripts\clean_japanese_history.py
```

确认数量后再执行删除：

```powershell
.\.venv\Scripts\python.exe scripts\clean_japanese_history.py --apply
```

语音文本会在合成前做轻量清理：

```text
删除括号和星号动作描写
狗修金 -> 主人
默认人格 -> 我
保留轻度口吃和省略号停顿
按完整句子分段，段间约 550ms 停顿
```

状态命令：

```text
/语音状态
```

本地目录：

```text
D:\AIchatbot\tts-validation
D:\AIchatbot\voice-samples
D:\AIchatbot\temp_audio
```

这些目录包含本地模型、音色样本、临时音频和测试音频，不应提交到 GitHub。

详细设计和验证记录见：

```text
docs/v1.1-voice-output-draft.md
```

## 本地人格聊天试用

专属人格聊天只作用于 `PERSONA_LLM_ROLE_CARD_KEYS` 明确列出的隔离人格。摘要是默认人格和独立人格共有的功能，但不跟随人格聊天路由：正式摘要、空窗状态卡和换话题摘要统一使用独立的 `SUMMARY_LLM_*` 配置，且分别写入各自角色数据库；即使以后把 `aike` 加入 `PERSONA_LLM_ROLE_CARD_KEYS`，也不会改变摘要路由。当前独立人格聊天和人格视觉目标均为 OpenAI 兼容接口的 `grok-4.5`；真实 `.env` 中的聊天 Key 由 `PERSONA_LLM_API_KEY` 提供，视觉在未单独设置 `PERSONA_VISION_API_KEY` 时回退使用该 Key。此前 Dolphin 试用因中文角色表现不合格已撤回：

```env
ENABLE_PERSONA_LLM_ROUTING=true
PERSONA_LLM_ROLE_CARD_KEYS=private-card-key
PERSONA_LLM_PROVIDER=openai
PERSONA_LLM_API_KEY=<provider-api-key>
PERSONA_LLM_BASE_URL=https://api.shuaiapi.com/v1
PERSONA_LLM_MODEL=grok-4.5
PERSONA_LLM_TIMEOUT_SECONDS=90
PERSONA_LLM_NUM_CTX=4096
# 仅用于 PERSONA_LLM_PROVIDER=ollama：本地人格聊天的默认生成上限（num_predict）。
# 不限制 openai 兼容云端接口（如 Grok）或爱可聊天；调用方显式指定的上限优先。
PERSONA_LLM_MAX_TOKENS=640
PERSONA_LLM_KEEP_ALIVE_SECONDS=0
```

8GB 显存与本地 TTS 共用时建议保持 `KEEP_ALIVE_SECONDS=0`。这会让每轮聊天承担模型冷启动时间，但模型回复完成后会立即释放，不会继续长期占用显存。测试当前是否仍驻留：

本地人格路由还会追加一条表达层约束：普通角色聊天回复应包含至少一处简短、具体、使用全角括号的动作描写；动作必须符合角色卡，不自动添加撒娇、安慰或亲昵情绪。纯信息、纯命令和极短确认可以不强行添加。

```powershell
ollama ps
```

人格视觉必须使用独立的远程配置，避免聊天改为 Ollama 后把视觉请求错误发送到本机文本模型：

```env
ENABLE_PERSONA_VISION_ROUTING=true
PERSONA_VISION_ROLE_CARD_KEYS=private-card-key
PERSONA_VISION_API_KEY=
PERSONA_VISION_BASE_URL=https://your-vision-provider.example/v1
PERSONA_VISION_MODEL=your-vision-model
PERSONA_VISION_TIMEOUT_SECONDS=90
```

本地人格路由失败时不会静默把私聊内容回退到云端。排查顺序为：`ollama list` 确认模型存在、`ollama ps` 检查驻留、确认 `127.0.0.1:11434` 可达，再查看 Bot 的脱敏错误类型。不要把真实角色卡、私聊内容或 `.env` 写入诊断记录和公开仓库。

## Web 记忆维护范围

记忆页和诊断页使用同一“记忆维护范围”选择器。选择固定账号后，页面展示人物、记忆库和会话命名空间；记忆统计、记忆技术证据与 MemoryRAG 一致性检查都使用该账号当前绑定的持久库。QQ 备用命令仍按接收消息的账号维护。

默认只采用唯一明确绑定的旧库账号。未知账号、异常角色卡绑定、仅进程内记忆、缺失库或不完整结构不会借用其他人格库。Web 统计只读聚合计数，不初始化、迁移或显示正文；记忆 RAG 计数不包含项目文档。

切换账号会取消旧请求和旧确认。绑定、持久记忆模式或相关索引配置变更后，旧确认被拒绝，需刷新绑定再确认。最近一致性结果按账号及配置版本区分，Owner Console 重启后清空。项目文档、模型、语音检查使用各自配置，不跟随此选择器更换。

具体维护入口和后续收敛计划见 `docs/maintenance-consolidation.md`。真实 QQ、模型、语音及场景在线验收在项目整理完成后统一进行。

## Git 提交

查看状态：

```powershell
cd D:\AIchatbot
D:\AIchatbot\tools\PortableGit\cmd\git.exe status
```

提交：

```powershell
D:\AIchatbot\tools\PortableGit\cmd\git.exe add .
D:\AIchatbot\tools\PortableGit\cmd\git.exe commit -m "Update chatbot"
```

推送：

```powershell
D:\AIchatbot\tools\PortableGit\cmd\git.exe push
```

不要提交以下内容：

- `.env`
- `tools/`
- `tts-validation/`
- `.venv/`
- `data/access.json`
- `data/chatbot.db`
- `logs/`
- `__pycache__/`
- `*.egg-info/`

这些已在 `.gitignore` 中忽略。
