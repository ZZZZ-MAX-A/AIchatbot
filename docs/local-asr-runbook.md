# 本地语音转文字

## 当前保留的版本

2026-10-25 按主人的实际试听结果，确定使用最初的 **SenseVoiceSmall INT8 + sherpa-onnx**。
保留独立环境 `tools/asr/.venv`，CPU 推理，默认 4 线程、中文（`zh`），不使用 CUDA 显存。
FP32、Whisper、Fun-ASR-Nano 的模型、专用运行程序、安装与转写适配代码、额外 CMD 和 ASR 专项测试代码均已删除。
比较报告、生成的测试素材和其他模型的转写结果已清理；原版此前的转写结果及 `voice-samples/` 原始录音保留。

已接入 QQ 主人私聊语音与 B 站视频音轨。转写过程不上传音频、不调用语言模型；转写后的聊天、视频理解仍按原模型配置计费，转写文字会增加输入 token。

QQ 主人私聊视频也已接入：`ENABLE_QQ_VIDEO_RECOGNITION=true`，每条一个视频、最多5分钟/100 MiB，自动语言识别台词加六张抽帧，沿用当前 QQ 角色卡、聊天与记忆。普通文字长度限制保持；台词作为本轮附加材料，失败不写记忆。详见 [QQ 视频使用与诊断](qq-video-runbook.md)。

## QQ 主人私聊语音

本机已启用 `ENABLE_QQ_VOICE_RECOGNITION=true`；两个 `.env.example` 模板默认关闭，其他部署需要显式开启。修改后重新启动 QQ 主程序生效。
正常启动 QQ 与 NapCat 后，主人直接发普通语音即可，不需要运行拖拽 CMD。首版只接主人私聊、每条消息一段语音，默认中文，转换后最多 50 MB、5 分钟。

入口调用本机 NapCat 的 `get_record(file=..., out_format="wav")`，优先使用转换后的 Base64，也支持转换后的本地文件；不会把原始 SILK 直接送给识别器。
识别成功后，将消息副本中的语音替换为带来源和时长标记的自动转写文字，再走原有 `handle_chat` / RootGraph / 角色卡 / 记忆持久化流程。
消息账号、主人身份、消息 ID、时间和会话归属保持；角色与记忆规则沿用已有实现。转写可能有同音字误差，不当作逐字准确记录。
语音入口作为日常聊天处理，不分发 QQ 管理命令；语音输入也不会强制切换成语音输出，回复方式沿用原设置。

`/语音识别状态`（别名 `/asr_status`）展示开关、环境、识别进程和待处理数量；此命令不会主动启动识别进程。
识别失败或静音只返回固定说明，不调用聊天模型、不新增本轮聊天记忆。重复消息在当前 QQ 进程内去重 10 分钟；QQ 转换/识别最多同时接收两条。

## 共用识别后台

`src/local_asr_service.py` 提供本地客户端和识别服务；`scripts/asr_service.py` 由客户端通过 `tools/asr/.venv` 自动启动。
QQ 主环境不安装 numpy/sherpa；首次任务才启动后台并加载 CPU 模型。空闲 5 分钟后识别进程自动退出，下次任务再启动。
服务只监听 `127.0.0.1` 的临时端口，使用本次进程随机口令；运行状态与口令保存在 Git 忽略的 `output/asr-runtime/service.json`，不要公开。
单个推理队列串行执行，最多 8 个请求；排队的 QQ 任务优先于 B 站任务，正在进行的推理不会被中断。
当前只保留一份识别模型，切换语言时替换实例；任务超时或后台不可用返回固定错误类别，不自动上传音频或切换云服务。
转换音频与识别暂存副本在任务结束后删除；NapCat 自己的原始媒体缓存不由本模块清理。服务运行日志为 `output/asr-runtime/service.log`，不写转写正文或认证口令。

真实模型与模拟 NapCat WAV 返回已验证转写、原消息不变、账号/时间保留、去重、静音和超长拒绝。2026-10-25 主人已发真实普通话语音并确认收到贴合内容的回复，QQ 语音入口通过实际验收。
已完成 102 项现有配置、权限/运行、聊天桥接、时间与记忆相关回归；本次临时集成验证代码不作为模型对比测试文件留在项目中。

## B 站视频语音理解

本机已启用 `ENABLE_BILIBILI_AUDIO_RECOGNITION=true`；模板默认关闭。自动浏览选中的视频、主人在 B 站私信分享的视频，都复用同一条浏览器视频读取和本地识别链路，不需要另开转写窗口。

继续使用爱可的专用 Edge 隐藏页面。优先读取已有字幕；字幕缺失或最后一条可用字幕未覆盖视频时长的 85% 时，尝试音轨转写。该比例只是补读规则，不代表字幕每个时间段都有覆盖。字幕 HTTP/身份/解析错误仍如实保留，不用转写掩盖错误。

音轨来自该页面原生 playurl 响应或页面已内嵌的 `__playinfo__`；校验 BVID、aid、当前分 P/cid 和时长。CDP Fetch/Network 用 networkId 关联；主音轨不符合 HTTPS CDN 读取限制时，在同一响应的备用地址中选择合规地址。不自行重新构造签名播放请求，不保存签名地址或 Cookie。

只下载独立 AAC 音轨，单次上限 32 MiB/45 秒下载预算，临时文件用后删除。每个视频所有分 P 合计最多转写 600 秒、6000 字，视频总材料预算 12000 字。默认自动语言识别，继续用原版 INT8/CPU；长视频通常只覆盖所读分 P 的开头，需要保留 `partial` 和实际秒数范围。

转写段用 A1/A2 等独立编号，感想与总结引用实际识别原句；抽帧仍为画面依据。没有原始音频输入给聊天模型，不能评价音色、配乐或音效，也不能把未读部分当作已看。视频理解结果、回复输入和当天小记保留转写范围；原转写不会整段挤入 QQ 短时聊天。

2026-10-25 实测 `BV1Uppw6yEMr`（962 秒）读取前 600 秒，取得 25 段/1894 字，和抽帧一起通过生产内容来源校验，整条读取约 45.08 秒，未调用总结模型、未发送私信。45 秒小范围试读约 8.26 秒，速度受网络和模型冷热状态影响。

本机自动浏览与私聊在空闲时已正常停止并隐藏重载，下次浏览时间、发送模式和收信数据库保留。新卡片的完整“转写→总结→私信回复”送达效果仍待主人实际验收；此前 QQ 语音和 B 站卡片回复已分别验收，不等于本次新增音轨链路也已验收。

来源与处理诊断保存在 B 站私有目录 `logs/browse-*.jsonl`：`audio_reason` 为 source_ready/source_unavailable、download_failed、decode_failed、transcription_failed、validation_failed、no_speech 或 transcribed。诊断不写转写正文和签名 URL。

## 离线文件怎么使用

将音频或视频文件拖到项目根目录的 **测试语音转文字.cmd** 图标上；也可以先双击入口，再把文件拖进窗口，按 Enter 开始。支持一次拖入多个文件。

每次结果保存在 `D:\AIchatbot\output\asr-transcripts\本次时间_随机后缀\`，包含逐文件 TXT、`识别报告.json`、`运行日志.log` 和 `运行结果.txt`。
窗口结束前会暂停，关闭窗口后结果仍然保留，不覆盖原始音视频。识别失败时查看本次运行日志。

WAV、MP3、M4A、MP4 等由内置 FFmpeg 解码为 16 kHz 单声道。单文件上限 500 MB、30 分钟，超限明确报错。

```powershell
# 项目目录 D:\AIchatbot；默认中文，CPU 4 线程
.\tools\asr\.venv\Scripts\python.exe scripts/asr_transcribe.py "D:\音频目录\录音.wav"

# 日语或中日混合内容可显式使用自动语言检测；这是原版自带能力
.\tools\asr\.venv\Scripts\python.exe scripts/asr_transcribe.py "D:\音频目录\录音.wav" --language auto

# 直接用 CLI 时手动保存 JSON 和逐文件 TXT；拖拽入口会自动保存
.\tools\asr\.venv\Scripts\python.exe scripts/asr_transcribe.py "D:\音频目录\录音.wav" --output output/asr-transcripts/manual/识别报告.json --text-dir output/asr-transcripts/manual
```

识别语言支持 `zh`、`auto`、`en`、`ja`、`ko`、`yue`；默认仍是中文。不再提供引擎、精度或重复对比选项。
转写结果可能含私人内容，`output/` 保持 Git 忽略。

## 安装与恢复

已安装时无需重新安装。换电脑或恢复文件时：

```powershell
.\.venv\Scripts\python.exe scripts/setup_local_asr.py
# 国内镜像；固定文件摘要仍会校验
.\.venv\Scripts\python.exe scripts/setup_local_asr.py --mirror --index-url https://mirrors.aliyun.com/pypi/simple
# 只校验或补齐原版权重与 tokens
.\.venv\Scripts\python.exe scripts/setup_local_asr.py --mirror --model-only
```

依赖固定在 `scripts/requirements-asr.txt`：sherpa-onnx 2.0.0、numpy 2.5.4、psutil 7.2.2、imageio-ffmpeg 0.6.0。
模型来自 `csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`，只加载 `model.int8.onnx` 和 `tokens.txt`。
权重 239,233,841 字节，SHA-256 为 `c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51`。
安装脚本不再下载测试样音。

## 识别边界与清理后验证

- 长音频按最长 25 秒窗口识别，优先在低能量处切分；时间戳为窗口边界，不是逐字对齐。
- 纯静音跳过；人名、口癖、背景音乐和多人同时说话仍可能误识别，不自动纠正原文。
- QQ 原始 SILK 已通过 NapCat 转 WAV 接入；B 站视频音轨也已接入。B 站私聊语音消息本身尚未适配。
- 模型在转写进程运行时加载，退出后释放内存；此前样本观测峰值约 400 MiB，实际随输入变化。

清理后已检查四个保留 Python 文件的语法、三个 CLI 的帮助入口及原始 INT8 权重摘要。
原有 CMD 已实际完成一次 5.592 秒中文音频转写，推理约 0.144 秒，TXT、JSON 与日志正常保存。
验证用样音和本次验证输出随后清理，不保留专项测试代码或比较素材。
