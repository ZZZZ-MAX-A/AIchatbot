"""LAN API for the owner's existing private conversation."""

import asyncio
import base64
import binascii
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
import hashlib
import hmac
import logging
from pathlib import Path
import secrets
import os
import tempfile
import time
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException, Path as ApiPath, Query, Request
from fastapi.responses import FileResponse, Response
from nonebot.adapters.onebot.v11 import Message, MessageSegment, PrivateMessageEvent
from pydantic import BaseModel

from src.local_asr_service import ASRServiceError, transcribe_file
from src.qq_video import MAX_SECONDS, QQVideoError, extract_frames, probe_video
from . import (
    MemoryAdminAction,
    build_chat_prompt_context,
    build_chat_user_content,
    chat_turn_scope,
    config,
    conversation_scope,
    generate_chat_text_response,
    record_owner_interaction_success,
    role_card_by_key,
    run_memory_admin_graph,
    schedule_scoped_chat_compression,
    schedule_remote_sticker_classifier_shadow,
)
from .database import PROJECT_ROOT, connect, ensure_database, utc_now
from .llm import is_unusable_reply
from .persona_memory_scope import persona_memory_database_scope
from .qq_video_runtime import format_video_evidence, video_evidence_scope
from .vision import (
    VISION_FAILURE_REPLY,
    all_vision_descriptions_failed,
    describe_images,
    is_vision_failure_description,
    sanitize_vision_description,
)

Kind = Literal["text", "image", "video", "voice"]
ROOT = PROJECT_ROOT / "data" / "mobile-chat"
MAX_BYTES = {"image": 12 * 1024**2, "video": 100 * 1024**2, "voice": 20 * 1024**2}
MIME_TYPES = {
    "image/jpeg": ("image", ".jpg"),
    "image/png": ("image", ".png"),
    "image/webp": ("image", ".webp"),
    "image/gif": ("image", ".gif"),
    "video/mp4": ("video", ".mp4"),
    "video/quicktime": ("video", ".mov"),
    "video/webm": ("video", ".webm"),
    "audio/mp4": ("voice", ".m4a"),
}

MEMORY_COMMANDS = (
    (("摘要状态", "summary_status"), MemoryAdminAction.SUMMARY_STATUS, ""),
    (("查看摘要", "summaries"), MemoryAdminAction.VIEW_SUMMARIES, ""),
    (("查看空窗摘要", "gap_scene_summaries"), MemoryAdminAction.VIEW_GAP_SCENE_SUMMARIES, ""),
    (("压缩当前会话", "压缩当前对话", "摘要压缩", "compress_session"), MemoryAdminAction.COMPRESS_SESSION, ""),
    (("查看长期记忆", "long_term_memories"), MemoryAdminAction.VIEW_LONG_TERM_MEMORY, ""),
    (("添加事实记忆", "add_fact_memory"), MemoryAdminAction.ADD_FACT_MEMORY, "内容"),
    (("添加偏好记忆", "add_preference_memory"), MemoryAdminAction.ADD_PREFERENCE_MEMORY, "内容"),
)
MEMORY_COMMAND_HELP = "\n".join(
    ["安卓可用的记忆命令："]
    + [f"/{names[0]}" + (f" {argument}" if argument else "") for names, _, argument in MEMORY_COMMANDS]
)


class PairRequest(BaseModel):
    code: str


class TextRequest(BaseModel):
    id: UUID
    text: str


class MemoryRequest(BaseModel):
    kind: Literal["fact", "preference"]
    content: str


class MobileReply:
    async def finish(self, _message):
        raise HTTPException(502, "角色暂时无法回复，请重试")


def owner_event(bot_id: str, text: str = "") -> PrivateMessageEvent:
    message = Message(MessageSegment.text(text))
    owner = int(config.bot_owner_qq)
    return PrivateMessageEvent(
        time=int(time.time()), self_id=int(bot_id), post_type="message",
        sub_type="friend", user_id=owner, message_type="private", message_id=0,
        message=message, original_message=message, raw_message=text, font=0,
        sender={"user_id": owner}, to_me=True,
    )


def storage_for(scope):
    return persona_memory_database_scope(scope.persona_id) if scope.memory_v2_active else nullcontext()


def prepare_storage():
    ensure_database()
    with connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS mobile_turns (
                session_key TEXT NOT NULL,
                request_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                user_message_id INTEGER NOT NULL,
                assistant_message_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                caption TEXT NOT NULL,
                mime TEXT NOT NULL,
                PRIMARY KEY (session_key, request_id)
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS mobile_reply_stickers (
                session_key TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                mime TEXT NOT NULL,
                content BLOB NOT NULL,
                PRIMARY KEY (session_key, message_id)
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS mobile_command_receipts (
                session_key TEXT NOT NULL,
                request_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                reply TEXT,
                compressed INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (session_key, request_id)
            )"""
        )


def recent_messages(
    key: str, before: int | None, limit: int, *, keyword: str = "",
    start: datetime | None = None, end: datetime | None = None, after: int | None = None,
):
    query = """SELECT m.id, m.role, m.content, COALESCE(m.occurred_at, m.created_at) AS time,
                      t.kind, t.caption, t.request_id, s.message_id AS sticker
               FROM chat_history AS m
               LEFT JOIN mobile_turns AS t ON t.session_key = m.session_key AND t.user_message_id = m.id
               LEFT JOIN mobile_reply_stickers AS s ON s.session_key = m.session_key AND s.message_id = m.id
               WHERE m.session_key = ? AND m.message_type = 'private'
                 AND m.role IN ('user', 'assistant')"""
    params = [key]
    if before is not None:
        query += " AND m.id < ?"
        params.append(before)
    if after is not None:
        query += " AND m.id >= ?"
        params.append(after)
    if keyword:
        query += " AND instr(lower(CASE WHEN t.kind IS NULL OR t.kind = 'text' THEN m.content ELSE t.caption END), lower(?)) > 0"
        params.append(keyword)
    if start is not None and end is not None:
        query += """ AND julianday(COALESCE(m.occurred_at, m.created_at)) >= julianday(?)
                     AND julianday(COALESCE(m.occurred_at, m.created_at)) < julianday(?)"""
        params.extend((start.isoformat(), end.isoformat()))
    query += " ORDER BY m.id ASC LIMIT ?" if after is not None else " ORDER BY m.id DESC LIMIT ?"
    with connect() as db:
        rows = db.execute(query, (*params, limit + 1)).fetchall()
    messages = []
    for row in rows[:limit] if after is not None else reversed(rows[:limit]):
        kind = row["kind"] or "text"
        messages.append({
            "id": row["id"], "role": row["role"], "time": row["time"], "kind": kind,
            "text": row["content"] if kind == "text" else row["caption"],
            "media": (row["request_id"] or "") if kind != "text" else "",
            "request_id": row["request_id"] or "",
            "sticker": row["sticker"],
        })
    return {"messages": messages, "has_more": len(rows) > limit}


def existing_turn(key: str, request_id: str, fingerprint: str):
    with connect() as db:
        row = db.execute(
            """SELECT fingerprint, assistant_message_id FROM mobile_turns
               WHERE session_key = ? AND request_id = ?""", (key, request_id),
        ).fetchone()
    if row is None:
        return None
    if row["fingerprint"] != fingerprint:
        raise HTTPException(409, "消息编号已用于另一条消息")
    return {"reply_id": row["assistant_message_id"]}


def commit_turn(key, event, request_id, fingerprint, kind, caption, mime, user_content, result):
    now = utc_now()
    with connect() as db:
        ids = []
        for role, content, time_kind in (
            ("user", user_content, "platform_sent"), ("assistant", result.stored_assistant, "reply_sent"),
        ):
            cursor = db.execute(
                """INSERT INTO messages
                   (session_key, message_type, user_id, role, content, created_at, occurred_at, time_kind)
                   VALUES (?, 'private', ?, ?, ?, ?, ?, ?)""",
                (key, str(event.user_id), role, content, now, now, time_kind),
            )
            ids.append(cursor.lastrowid)
        db.execute(
            "INSERT INTO mobile_turns VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (key, request_id, fingerprint, *ids, kind, caption, mime),
        )
    return {"reply_id": ids[1]}


def store_reply_sticker(scope, message_id: int, source: Path):
    mime = next((mime for mime, (kind, suffix) in MIME_TYPES.items()
                 if kind == "image" and suffix == source.suffix.lower()), None)
    if source.suffix.lower() == ".jpeg":
        mime = "image/jpeg"
    if mime is None:
        raise ValueError("Unsupported sticker image type")
    content = source.read_bytes()
    with storage_for(scope), connect() as db:
        inserted = db.execute(
            """INSERT INTO mobile_reply_stickers (session_key, message_id, mime, content)
               SELECT session_key, id, ?, ? FROM chat_history
               WHERE session_key = ? AND id = ? AND role = 'assistant'""",
            (mime, content, scope.runtime_session_key, message_id),
        )
        if not inserted.rowcount:
            raise FileNotFoundError("Reply no longer exists")


async def prepare_media(kind: Kind, path: Path | None, scope):
    if path is None:
        return "", [], ""
    if kind == "voice":
        try:
            # The existing ASR worker uses the default queue for interactive chat.
            result = await asyncio.to_thread(transcribe_file, path, language="auto", max_seconds=60)
        except ASRServiceError:
            raise HTTPException(422, "语音转写失败，请重录") from None
        transcript = result.get("text", "").strip()
        if not transcript:
            raise HTTPException(422, "没有识别到清楚的语音")
        return transcript, [], ""
    if kind == "image":
        vision_config = replace(config, vision_trusted_local_roots=(path.parent,))
        images = await describe_images(vision_config, [str(path)], role_card_key=scope.role_card_key)
        if not images or all_vision_descriptions_failed(images):
            raise HTTPException(422, "图片识别暂时不可用")
        return "", images, ""
    try:
        info = await asyncio.to_thread(probe_video, path)
        if not info.has_video:
            raise HTTPException(422, "没有找到视频画面")
        frames = await asyncio.to_thread(extract_frames, path, path.parent, info, count=3)
    except QQVideoError:
        raise HTTPException(422, "视频无法读取或超过时长限制") from None
    transcript, audio_status = None, "no_audio"
    if info.has_audio:
        try:
            transcript = await asyncio.to_thread(transcribe_file, path, language="auto", max_seconds=MAX_SECONDS)
            audio_status = "transcribed" if transcript.get("text", "").strip() else "no_speech"
        except ASRServiceError:
            audio_status = "transcription_failed"
    observations = []
    if frames:
        descriptions = await describe_images(config, [data for _, data in frames], role_card_key=scope.role_card_key)
        observations = [
            (seconds, sanitize_vision_description(description))
            for (seconds, _), description in zip(frames, descriptions)
            if description.strip() and not is_vision_failure_description(description)
        ]
    if audio_status != "transcribed" and not observations:
        raise HTTPException(422, "没有识别到可用的视频画面或台词")
    evidence = format_video_evidence(info, transcript, audio_status, observations, platform="安卓")
    return "", [], evidence


def create_mobile_app(
    bot_id: str, pairing_code: str, *, portrait: Path | None = None, name: str = "",
    additional_roles: list[tuple[str, Path | None, str]] | None = None,
    prefix: str = "/mobile/v1", paired_token: str | None = None,
):
    initial = owner_event(bot_id)
    initial_scope = conversation_scope(initial)
    if initial_scope.configuration_error or (initial_scope.routing_v2_active and not initial_scope.memory_v2_active):
        raise ValueError("请选择已配置角色且开启持久记忆的 QQ 机器人账号")
    card = role_card_by_key(initial_scope.role_card_key)
    with storage_for(initial_scope):
        prepare_storage()
    role_name = name or (card.title if card else config.bot_name)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    token = paired_token or hmac.new(pairing_code.encode(), f"mobile:{bot_id}:{initial.user_id}:{initial_scope.runtime_session_key}".encode(), hashlib.sha256).hexdigest()
    storage_key = f"{bot_id}:{initial_scope.runtime_session_key}"
    profile_id = hashlib.sha256(storage_key.encode()).hexdigest()[:24]
    media_dir = ROOT / "media" / profile_id
    media_dir.mkdir(parents=True, exist_ok=True)
    upload_slots = asyncio.Semaphore(2)
    command_write_lock = asyncio.Lock()

    def authorize(value):
        if not value or not hmac.compare_digest(value.encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, "请重新配对")

    role_profile = {"id": profile_id, "name": role_name, "portrait": bool(portrait and portrait.is_file())}

    @app.get(f"{prefix}/health")
    async def health():
        return {"service": "aichatbot", "version": 1}

    @app.post(f"{prefix}/pair")
    async def pair(data: PairRequest):
        if not secrets.compare_digest(data.code.strip().encode(), pairing_code.encode()):
            raise HTTPException(401, "配对码有误")
        return {"token": token}

    @app.get(f"{prefix}/profile")
    async def profile(authorization: str | None = Header(default=None)):
        authorize(authorization)
        return role_profile

    @app.get(f"{prefix}/portrait")
    async def get_portrait(authorization: str | None = Header(default=None)):
        authorize(authorization)
        if portrait is None or not portrait.is_file():
            raise HTTPException(404)
        return FileResponse(portrait)

    @app.get(f"{prefix}/messages")
    async def history(before: int | None = Query(None, ge=1, le=2**63 - 1), authorization: str | None = Header(default=None)):
        authorize(authorization)
        with storage_for(initial_scope):
            return recent_messages(initial_scope.runtime_session_key, before, 30)

    @app.get(f"{prefix}/messages/search")
    async def search_history(
        before: int | None = Query(None, ge=1, le=2**63 - 1),
        q: str = Query("", max_length=200),
        start: datetime | None = None, end: datetime | None = None,
        authorization: str | None = Header(default=None),
    ):
        authorize(authorization)
        keyword = q.strip()
        if start is not None or end is not None:
            if start is None or end is None or start.utcoffset() is None or end.utcoffset() is None or start >= end:
                raise HTTPException(422, "请输入有效的日期范围")
        elif not keyword:
            raise HTTPException(422, "请输入关键词或选择日期")
        with storage_for(initial_scope):
            return recent_messages(initial_scope.runtime_session_key, before, 30, keyword=keyword, start=start, end=end)

    @app.get(f"{prefix}/messages/around/{{message_id}}")
    async def around_message(
        message_id: int = ApiPath(ge=1, le=2**63 - 1),
        authorization: str | None = Header(default=None),
    ):
        authorize(authorization)
        key = initial_scope.runtime_session_key
        with storage_for(initial_scope):
            newer = recent_messages(key, None, 16, after=message_id)["messages"]
            if not newer or newer[0]["id"] != message_id:
                raise HTTPException(404, "这条消息已删除")
            older = recent_messages(key, message_id, 15)["messages"]
        return {"messages": older + newer, "has_more": False}

    @app.delete(f"{prefix}/messages/{{message_id}}", status_code=204)
    async def delete_message(
        message_id: int = ApiPath(ge=1, le=2**63 - 1),
        authorization: str | None = Header(default=None),
    ):
        authorize(authorization)
        key = initial_scope.runtime_session_key
        async with chat_turn_scope(initial, key):
            with storage_for(initial_scope), connect() as db:
                deleted = db.execute(
                    """DELETE FROM messages
                       WHERE id = ? AND session_key = ? AND message_type = 'private'
                         AND role IN ('user', 'assistant')""",
                    (message_id, key),
                )
                db.execute(
                    """DELETE FROM archived_messages
                       WHERE id = ? AND session_key = ? AND message_type = 'private'
                         AND role IN ('user', 'assistant')""",
                    (message_id, key),
                )
                db.execute(
                    "DELETE FROM mobile_reply_stickers WHERE session_key = ? AND message_id = ?",
                    (key, message_id),
                )
                if deleted.rowcount:
                    db.execute(
                        """DELETE FROM gap_scene_summaries
                           WHERE session_key = ? AND ? BETWEEN message_start_id AND message_end_id""",
                        (key, message_id),
                    )

    @app.get(f"{prefix}/memory")
    async def view_memory(authorization: str | None = Header(default=None)):
        authorize(authorization)
        execution = await run_memory_admin_graph(initial, MemoryAdminAction.VIEW_LONG_TERM_MEMORY)
        if execution.state.error:
            raise HTTPException(409, execution.state.reply_text)
        return {"text": execution.state.reply_text}

    @app.post(f"{prefix}/memory", status_code=201)
    async def add_memory(data: MemoryRequest, authorization: str | None = Header(default=None)):
        authorize(authorization)
        content = data.content.strip()
        if not 1 <= len(content) <= 4000:
            raise HTTPException(422, "请输入 1 至 4000 字")
        action = (MemoryAdminAction.ADD_FACT_MEMORY if data.kind == "fact"
                  else MemoryAdminAction.ADD_PREFERENCE_MEMORY)
        async with chat_turn_scope(initial, initial_scope.runtime_session_key):
            execution = await run_memory_admin_graph(initial, action, content=content)
        if execution.state.error:
            raise HTTPException(409, execution.state.reply_text)
        return {"id": execution.state.metadata["memory_id"]}

    @app.post(f"{prefix}/commands")
    async def command(data: TextRequest, authorization: str | None = Header(default=None)):
        authorize(authorization)
        text = data.text.strip()
        if not text.startswith("/") or len(text) > 4000:
            raise HTTPException(422, "请输入以 / 开头、最多 4000 字的命令")
        parts = text[1:].split(maxsplit=1)
        name = parts[0] if parts else ""
        content = parts[1] if len(parts) > 1 else ""
        if name in ("", "权限帮助", "白名单帮助", "管理帮助"):
            return {"reply": MEMORY_COMMAND_HELP}
        match = next(((action, argument) for names, action, argument in MEMORY_COMMANDS if name in names), None)
        if match is None:
            return {"reply": f"安卓暂未支持 /{name}。输入 /权限帮助 查看可用命令。"}
        action, argument = match
        if bool(argument) != bool(content):
            return {"reply": f"用法：/{name}" + (f" {argument}" if argument else "")}
        if action not in (MemoryAdminAction.COMPRESS_SESSION, MemoryAdminAction.ADD_FACT_MEMORY,
                          MemoryAdminAction.ADD_PREFERENCE_MEMORY):
            execution = await run_memory_admin_graph(initial, action)
            return {"reply": execution.result.reply_text}

        key = initial_scope.runtime_session_key
        request_id = str(data.id)
        fingerprint = hashlib.sha256(text.encode()).hexdigest()
        with storage_for(initial_scope):
            async with command_write_lock:
                with connect() as db:
                    row = db.execute(
                        """SELECT fingerprint, reply, compressed FROM mobile_command_receipts
                           WHERE session_key = ? AND request_id = ?""",
                        (key, request_id),
                    ).fetchone()
                    if row is not None:
                        if row["fingerprint"] != fingerprint:
                            raise HTTPException(409, "命令编号已用于另一条命令")
                        return {
                            "reply": row["reply"] or "上次执行结果未确认，请先查看摘要状态或长期记忆。",
                            "compressed": row["reply"] is None or bool(row["compressed"]),
                        }
                    db.execute(
                        "INSERT INTO mobile_command_receipts (session_key, request_id, fingerprint) VALUES (?, ?, ?)",
                        (key, request_id, fingerprint),
                    )
                if action == MemoryAdminAction.COMPRESS_SESSION:
                    # The existing compression action acquires this session's history lock.
                    execution = await run_memory_admin_graph(initial, action)
                else:
                    async with chat_turn_scope(initial, key):
                        execution = await run_memory_admin_graph(initial, action, content=content)
                reply = execution.result.reply_text
                compressed = bool(execution.state.metadata.get("compressed"))
                with connect() as db:
                    db.execute(
                        """UPDATE mobile_command_receipts SET reply = ?, compressed = ?
                           WHERE session_key = ? AND request_id = ?""",
                        (reply, compressed, key, request_id),
                    )
                return {"reply": reply, "compressed": compressed}

    async def send(request_id: UUID, kind: Kind, caption: str, mime="", file: Path | None = None, digest=""):
        if len(caption) > 4000 or (not caption and kind == "text"):
            raise HTTPException(422, "请输入 1 至 4000 字")
        request_key = str(request_id)
        fingerprint = hashlib.sha256(f"{kind}\n{mime}\n{digest}\n{caption}".encode()).hexdigest()
        key = initial_scope.runtime_session_key
        path = media_dir / request_key
        async with chat_turn_scope(initial, key):
            with storage_for(initial_scope):
                replay = existing_turn(key, request_key, fingerprint)
                if replay:
                    return replay
                transcript, images, evidence = await prepare_media(kind, file, initial_scope)
                text = "\n".join(part for part in (caption, f"[安卓语音转写]\n{transcript}" if transcript else "") if part)
                if not text and kind != "text":
                    text = {"image": "[图片]", "video": "[视频]"}[kind]
                event = owner_event(bot_id, text)
                persona_memory_id = initial_scope.persona_id if initial_scope.memory_v2_active else ""
                prompt = await build_chat_prompt_context(
                    event, key, query=text, semantic_voice=False, has_image_context=bool(images),
                    persistent_memory_enabled=True, persona_memory_id=persona_memory_id,
                )
                with video_evidence_scope(evidence):
                    user_content = build_chat_user_content(
                        text, images, semantic_voice=False, semantic_goal="", preserve_original=False,
                    )
                result = await generate_chat_text_response(
                    event, MobileReply(), prompt, user_content, role_card_key=initial_scope.role_card_key,
                )
                if result is None or not result.interaction_success_eligible or is_unusable_reply(result.stored_assistant):
                    raise HTTPException(502, "角色暂时无法回复，请重试")
                if file:
                    os.replace(file, path)
                try:
                    saved = commit_turn(key, event, request_key, fingerprint, kind, caption or transcript, mime, user_content.stored, result)
                except Exception:
                    if file:
                        path.unlink(missing_ok=True)
                    raise
            record_owner_interaction_success(event)
            try:
                await schedule_scoped_chat_compression(key, event, persona_memory_id=persona_memory_id)
            except Exception:
                logging.getLogger(__name__).exception("Could not schedule mobile chat compression")
            sticker = None
            if config.enable_chat_sticker_attachments and result.reply != VISION_FAILURE_REPLY:
                async def attach_sticker(_recipient: int, source: Path) -> None:
                    await asyncio.to_thread(store_reply_sticker, initial_scope, saved["reply_id"], source)

                sticker = schedule_remote_sticker_classifier_shadow(
                    None, event, text, result.reply, sender=attach_sticker,
                )
        if sticker is not None:
            await asyncio.wait({sticker})
        return saved

    @app.post(f"{prefix}/messages")
    async def send_text(data: TextRequest, authorization: str | None = Header(default=None)):
        authorize(authorization)
        return await send(data.id, "text", data.text.strip())

    @app.post(f"{prefix}/media/{{request_id}}/{{kind}}")
    async def upload(request_id: UUID, kind: Literal["image", "video", "voice"], request: Request,
                     authorization: str | None = Header(default=None), x_caption: str = Header(default="")):
        authorize(authorization)
        mime = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if mime not in MIME_TYPES or MIME_TYPES[mime][0] != kind:
            raise HTTPException(415, "此媒体格式暂不支持")
        try:
            caption = base64.b64decode(x_caption, validate=True).decode().strip()
        except (ValueError, binascii.Error):
            raise HTTPException(422, "附言格式有误") from None
        if len(caption.encode()) > 4800:
            raise HTTPException(422, "附件附言太长，请缩短后重试")
        async with upload_slots:
            with tempfile.TemporaryDirectory(dir=media_dir) as temp:
                path = Path(temp) / ("original" + MIME_TYPES[mime][1])
                size = 0
                digest = hashlib.sha256()
                with path.open("wb") as stream:
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > MAX_BYTES[kind]:
                            raise HTTPException(413, "附件太大")
                        digest.update(chunk)
                        stream.write(chunk)
                if not size:
                    raise HTTPException(422, "附件为空")
                return await send(request_id, kind, caption, mime, path, digest.hexdigest())

    @app.get(f"{prefix}/stickers/{{message_id}}")
    async def download_sticker(
        message_id: int = ApiPath(ge=1, le=2**63 - 1),
        authorization: str | None = Header(default=None),
    ):
        authorize(authorization)
        with storage_for(initial_scope), connect() as db:
            row = db.execute(
                """SELECT s.mime, s.content FROM mobile_reply_stickers AS s JOIN chat_history AS m
                     ON m.id = s.message_id AND m.session_key = s.session_key AND m.role = 'assistant'
                   WHERE s.session_key = ? AND s.message_id = ?""",
                (initial_scope.runtime_session_key, message_id),
            ).fetchone()
        if row is None:
            raise HTTPException(404, "表情已不可用")
        return Response(row["content"], media_type=row["mime"])

    @app.get(f"{prefix}/media/{{request_id}}")
    async def download(request_id: UUID, authorization: str | None = Header(default=None)):
        authorize(authorization)
        with storage_for(initial_scope), connect() as db:
            row = db.execute(
                """SELECT t.mime FROM mobile_turns AS t JOIN chat_history AS m
                     ON m.id = t.user_message_id AND m.session_key = t.session_key
                   WHERE t.session_key = ? AND t.request_id = ? AND t.mime != ''""",
                (initial_scope.runtime_session_key, str(request_id)),
            ).fetchone()
        path = media_dir / str(request_id)
        if row is None or not path.is_file():
            raise HTTPException(404, "附件已不可用")
        return FileResponse(path, media_type=row["mime"])

    if paired_token is None:
        roles = [role_profile]
        for other_bot_id, other_portrait, other_name in additional_roles or []:
            other_scope = conversation_scope(owner_event(other_bot_id))
            if other_scope.configuration_error or (other_scope.routing_v2_active and not other_scope.memory_v2_active):
                continue
            other_id = hashlib.sha256(f"{other_bot_id}:{other_scope.runtime_session_key}".encode()).hexdigest()[:24]
            child = create_mobile_app(
                other_bot_id, pairing_code, portrait=other_portrait, name=other_name,
                prefix=f"{prefix}/roles/{other_id}", paired_token=token,
            )
            app.include_router(child.router)
            card = role_card_by_key(other_scope.role_card_key)
            roles.append({
                "id": other_id, "name": other_name or (card.title if card else config.bot_name),
                "portrait": bool(other_portrait and other_portrait.is_file()),
            })

        @app.get(f"{prefix}/roles")
        async def list_roles(authorization: str | None = Header(default=None)):
            authorize(authorization)
            return {"roles": roles}

    return app
