"""QQ voice intake; normalization only, existing chat owns persona and memory."""
from __future__ import annotations

import asyncio
import base64
import binascii
from pathlib import Path
import tempfile
import time

from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.local_asr_service import ASRServiceError, RUNTIME, ROOT, read_state, _request, transcribe_file


MAX_RECORD_BYTES = 50 * 1024 * 1024
_seen: dict[tuple, float] = {}
_pending = 0


class QQVoiceError(RuntimeError):
    pass


async def _run_blocking(function, *args, **kwargs):
    # A cancelled chat must not remove WAV/staging while a worker still uses it.
    task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError as cancelled:
        try:
            await task
        except Exception:
            pass
        raise cancelled


def record_file_refs(event) -> list[str]:
    refs = []
    for segment in event.message:
        kind = getattr(segment, "type", None)
        data = getattr(segment, "data", None)
        if kind is None and isinstance(segment, dict):
            kind, data = segment.get("type"), segment.get("data")
        if str(kind or "") != "record":
            continue
        if not isinstance(data, dict):
            raise QQVoiceError("record_reference_invalid")
        value = str(data.get("file") or data.get("file_id") or "").strip()
        if not value or len(value) > 8192:
            raise QQVoiceError("record_reference_invalid")
        refs.append(value)
    return refs


def event_has_record(event) -> bool:
    return any((segment.get("type") if isinstance(segment, dict) else getattr(segment, "type", "")) == "record"
               for segment in event.message)


def _save_record(payload, target: Path):
    """Only read get_record's result, never a path from the user's message."""
    if not isinstance(payload, dict):
        raise QQVoiceError("record_response_invalid")
    encoded = payload.get("base64")
    if isinstance(encoded, str) and encoded:
        if len(encoded) > (MAX_RECORD_BYTES + 2) // 3 * 4:
            raise QQVoiceError("record_too_large")
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise QQVoiceError("record_response_invalid") from None
        if not 0 < len(raw) <= MAX_RECORD_BYTES:
            raise QQVoiceError("record_too_large")
        target.write_bytes(raw)
        return
    # Installed NapCat returns both converted WAV and base64. A local-file-only
    # response is supported too; never fall back to the original raw SILK input.
    value = str(payload.get("file") or "").strip()
    if not value or "://" in value:
        raise QQVoiceError("converted_record_unavailable")
    try:
        source = Path(value).resolve(strict=True)
        if not source.is_file() or not 0 < source.stat().st_size <= MAX_RECORD_BYTES:
            raise QQVoiceError("record_too_large")
        with source.open("rb") as src, target.open("xb") as dst:
            total = 0
            while chunk := src.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_RECORD_BYTES:
                    raise QQVoiceError("record_too_large")
                dst.write(chunk)
    except OSError:
        raise QQVoiceError("converted_record_unavailable") from None


async def transcribe_owner_event(bot, event, *, max_seconds=300, language="zh"):
    """Caller must authorize owner/private/persona BEFORE invoking this function.

    Return a copied event with transcribed user content, or None for a duplicate.
    The event identity and message timestamp are retained for existing memory.
    """
    global _pending
    refs = record_file_refs(event)
    if len(refs) != 1:
        raise QQVoiceError("one_record_per_message")
    key = (str(event.self_id), str(event.user_id), str(event.message_id), str(event.time))
    now = time.monotonic()
    for item, created in list(_seen.items()):
        if now - created > 600:
            _seen.pop(item, None)
    if key in _seen:
        return None
    if _pending >= 2:
        raise QQVoiceError("voice_queue_busy")
    if len(_seen) >= 256:
        _seen.pop(next(iter(_seen)))
    _seen[key] = now
    _pending += 1
    try:
        try:
            payload = await asyncio.wait_for(bot.call_api("get_record", file=refs[0], out_format="wav"), timeout=45)
        except Exception:
            raise QQVoiceError("record_conversion_failed") from None
        RUNTIME.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="qq-voice-", dir=RUNTIME) as temp:
            path = Path(temp) / "converted.wav"
            await _run_blocking(_save_record, payload, path)
            try:
                result = await _run_blocking(transcribe_file, path, language=language,
                                             max_seconds=max_seconds, source="qq")
            except ASRServiceError as exc:
                raise QQVoiceError(str(exc)) from None
        text = result.get("text", "").strip()
        if not text:
            raise QQVoiceError("no_speech_detected")
        if len(text) > 20000:
            raise QQVoiceError("transcript_too_long")
        duration = float(result["audio_seconds"])
        replacement = MessageSegment.text(
            f"[QQ语音自动转写，时长约{duration:.1f}秒；可能存在同音字误识别]\n{text}")
        message = Message()
        for segment in event.message:
            message.append(replacement if segment.type == "record" else segment)
        copied = event.model_copy(deep=True)
        copied.message = message
        copied.raw_message = str(message)
        return copied
    except (OSError, ValueError, TypeError, KeyError):
        raise QQVoiceError("voice_processing_failed") from None
    finally:
        _pending -= 1


def status_lines(enabled: bool) -> list[str]:
    environment = ROOT / "tools/asr/.venv/Scripts/python.exe"
    model = ROOT / "tools/asr/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/model.int8.onnx"
    status = "尚未启动，收到语音后自动启动"
    state = read_state()
    if state:
        try:
            live = _request(state, "/status")
            status = ("运行中，模型已加载" if live.get("model_loaded") else "运行中，模型待加载")
            status += f"；正在处理/等待 {live.get('active', 0)} 条"
        except ASRServiceError:
            status = "当前未运行，下次收到语音时尝试启动"
    return ["QQ 语音识别：" + ("开启" if enabled else "关闭"),
            "模型：SenseVoiceSmall INT8，CPU 4 线程，默认中文",
            "环境/权重：" + ("已就绪" if environment.is_file() and model.is_file() else "缺失"),
            "范围：主人私聊，一条消息一段语音，最多5分钟/50 MB",
            "识别后台：" + status,
            "空闲5分钟后自动退出；识别文字沿用原有聊天记忆。"]


def voice_failure_reply(code: str) -> str:
    if code == "no_speech_detected":
        return "这条语音没有识别到清楚的说话内容，可以再说一遍吗？"
    if code in {"voice_queue_busy", "service_busy", "service_start_busy"}:
        return "前面的语音还在处理中，稍等一下再发给我吧。"
    if code == "record_too_large":
        return "这条语音文件太大了，请分成短一些的语音再发。"
    if code == "one_record_per_message":
        return "请一次发一条语音，我会逐条听。"
    if code == "record_conversion_failed":
        return "这条 QQ 语音没能读取或转换成功，请再发一条试试。"
    if code == "audio_decode_or_recognition_failed":
        return "这条语音没能完成识别，可能是格式异常或超过了5分钟，请换成短一些的语音再发。"
    return "这条语音本次没有识别成功，可以稍后重发，或者先用文字告诉我。"
