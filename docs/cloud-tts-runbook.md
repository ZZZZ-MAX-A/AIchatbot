# 云端 TTS 运行说明

正式语音仍通过 `TTS_SERVICE_URL=http://127.0.0.1:7861` 调用，但 7861 现在只是轻量本机转接服务，不加载本地模型、不使用 GPU。

- 爱可：`qwen-audio-3.1-tts-flash`，模型绑定音色 ID 在 `.env` 的 `TTS_VOICE`。
- 凛音：`cosyvoice-v3.5-flash`，模型绑定音色 ID 在 `.env` 的 `LINYIN_TTS_VOICE`。
- `TTS_MODEL` 和 `LINYIN_TTS_MODEL` 只声明模型路由；API Key 只从本机 `.env` 读取，不写入响应或日志。
- 中文按 1.0 生成，纯日语单元按 0.8 生成。中文中的日语引号台词会拆成独立合成单元，再无缝拼接。
- 爱可的 Qwen 3.1 Flash 使用种子 42，凛音及其他模型仍用 0；分段诊断包含实际种子。2026-10-26 的同文试听中，用户反馈 B（只将种子从 0 改为 42）的电音明显改善，据此沿用；这不代表所有文本都不会出现电音，原文和标点不作替换。
- 角色动作括号不会朗读，爱可、狗修金等称呼保留原文。分段不再额外插入 550ms 停顿。
- `/health` 只检查配置和转接服务，不调用付费合成；首次真正语音请求才产生云端合成费用。
- 单次文字上限 260 字，生成音频上限 60 秒（实际值由 `.env` 中 `TTS_MAX_CHARS`、`TTS_MAX_TOTAL_SECONDS` 决定）。`/语音状态` 可以查看限制。
- 当前默认冷却 10 秒（`TTS_COOLDOWN_SECONDS`），只有 QQ 确认语音发送成功后才开始计时；超长、合成失败或发送失败不占用冷却。TTS 失败会按超时、连接、限流、授权、模型、云端请求或音频校验分类提示，并在安全错误日志中保留诊断。
- 同一会话有语音正在合成或发送时提示“上一条还在处理中”，与成功发送后的冷却区分。`logs/cloud-tts.jsonl` 记录人格、模型、文本长度、分段数、时长限制、耗时和安全错误类别/HTTP 状态，不记录朗读原文、音色 ID、下载链接或 Key。

启动：机器人开启 `TTS_AUTO_START=true` 时，会在第一次语音请求前隐藏启动服务。也可运行 `scripts/start-tts-service.ps1` 手动启动。

服务健康检查：

```powershell
Invoke-RestMethod http://127.0.0.1:7861/health | ConvertTo-Json
```

旧的 `tts-validation/index-tts-main` 和 `index-tts-main.zip` 已移除；`tts-validation/outputs` 只保留历史试听资料，不参与生产。
