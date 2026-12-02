from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
import sqlite3
import time
from typing import Any
from uuid import uuid4


MAX_DELAY_MINUTES = 60
FOLLOW_UP_BODY_LIMIT = 200
ACTIVE_CHAT_GAP_SECONDS = 15 * 60
FOLLOW_UP_TOOL_NAME = "schedule_chat_follow_up"
FOLLOW_UP_CONTEXT = (
    "[私聊离开后跟进]\n"
    "只有这次已经连续聊了几轮、对方明确说要暂时离开去做别的事，且有具体话题值得稍后接续时，"
    "才考虑调用 schedule_chat_follow_up。普通告别、晚安、短聊和单纯没回消息都无需安排。"
    "工具正文会在你发完当前回复、等过指定分钟数后，作为一条独立的新消息发给对方。"
    "站在那个稍后的时间点写正文，比如对方去跑测试，稍后可以问‘刚才那组测试跑得怎么样？’。"
    "当前回复照常接住这次告别，把未来正文只写在工具参数里。"
    "工具返回 prepared 表示正文已准备好，系统会在当前回复成功发送后才安排，当前回复无需汇报操作。"
    "如果对方提前发来任何消息，原跟进会自动取消。每次离开最多跟进一次。"
)
FOLLOW_UP_TOOL = {
    "type": "function",
    "function": {
        "name": FOLLOW_UP_TOOL_NAME,
        "description": "准备在当前回复结束且对方暂时离开后发送的一条独立私聊跟进消息。",
        "parameters": {
            "type": "object",
            "properties": {
                "delay_minutes": {"type": "integer", "minimum": 1, "maximum": MAX_DELAY_MINUTES},
                "message": {
                    "type": "string", "minLength": 1, "maxLength": FOLLOW_UP_BODY_LIMIT,
                    "description": "届时直接发送的正文。以等待结束后的视角接续离开前的具体话题。",
                },
            },
            "required": ["delay_minutes", "message"],
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class FollowUpDraft:
    delay_minutes: int
    message: str = field(repr=False)

    def __post_init__(self) -> None:
        if type(self.delay_minutes) is not int or not 1 <= self.delay_minutes <= MAX_DELAY_MINUTES:
            raise ValueError("follow-up delay must be 1–60 minutes")
        if not isinstance(self.message, str) or not 1 <= len(self.message.strip()) <= FOLLOW_UP_BODY_LIMIT:
            raise ValueError("invalid follow-up message")
        object.__setattr__(self, "message", self.message.strip())

    @classmethod
    def from_arguments(cls, arguments: object) -> FollowUpDraft:
        if not isinstance(arguments, dict) or arguments.keys() != {"delay_minutes", "message"}:
            raise ValueError("invalid follow-up arguments")
        return cls(arguments["delay_minutes"], arguments["message"])


class FollowUpTools:
    schema = FOLLOW_UP_TOOL
    context = FOLLOW_UP_CONTEXT

    def __init__(self) -> None:
        self.draft: FollowUpDraft | None = None

    def execute(self, arguments: object) -> dict[str, object]:
        if self.draft is not None:
            return {"status": "already_prepared"}
        try:
            self.draft = FollowUpDraft.from_arguments(arguments)
        except ValueError:
            return {"status": "invalid_arguments"}
        return {"status": "prepared", "delay_minutes": self.draft.delay_minutes}


@dataclass(frozen=True)
class PendingFollowUp:
    id: str
    bot_id: str
    user_id: str
    persona_id: str
    role_card_key: str
    session_key: str
    origin_message_id: int
    message: str = field(repr=False)
    due_at: float
    expires_at: float

    @property
    def target(self) -> tuple[str, str]:
        return self.bot_id, self.user_id


class ChatFollowUps:
    def __init__(
        self,
        path: Path,
        deliver: Callable[[PendingFollowUp], Awaitable[None]],
        *,
        on_error: Callable[[Exception], None],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = path
        self._deliver = deliver
        self._on_error = on_error
        self.clock = clock
        self._latest_messages: dict[tuple[str, str], int] = {}
        self._recent_replies: dict[tuple[str, str], list[tuple[int, float]]] = {}
        self._pending: dict[tuple[str, str], tuple[PendingFollowUp, asyncio.Task[None]]] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=1)

    async def restore(self) -> None:
        if not self.path.is_file():
            return
        try:
            with closing(self._connect()) as connection, connection:
                connection.execute("DELETE FROM chat_follow_ups WHERE expires_at <= ?", (self.clock(),))
                rows = connection.execute(
                    "SELECT id, bot_id, user_id, persona_id, role_card_key, session_key, "
                    "origin_message_id, message, due_at, expires_at FROM chat_follow_ups"
                ).fetchall()
            for row in rows:
                pending = PendingFollowUp(*row)
                if pending.target in self._pending:
                    continue
                seen_message = self._latest_messages.get(pending.target)
                if seen_message is not None and seen_message != pending.origin_message_id:
                    self._delete(pending)
                else:
                    self._start_timer(pending)
        except Exception as exc:
            self._on_error(exc)

    async def stop(self) -> None:
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._pending.clear()
        self._latest_messages.clear()
        self._recent_replies.clear()

    def record_reply(self, target: tuple[str, str], message_id: int, completed_at: float) -> None:
        replies = self._recent_replies.setdefault(target, [])
        if replies and replies[-1][0] == message_id:
            return
        replies.append((message_id, completed_at))
        del replies[:-2]

    def is_active_chat(self, target: tuple[str, str], message_id: int) -> bool:
        replies = self._recent_replies.get(target, ())
        return (
            self._latest_messages.get(target) == message_id
            and len(replies) == 2
            and replies[-1][0] != message_id
            and self.clock() - replies[-1][1] <= ACTIVE_CHAT_GAP_SECONDS
            and replies[-1][1] - replies[-2][1] <= ACTIVE_CHAT_GAP_SECONDS
        )

    def observe_message(self, bot_id: str, user_id: str, message_id: int) -> None:
        target = bot_id, user_id
        current = self._pending.get(target)
        if self._latest_messages.get(target) == message_id or (
            current is not None and current[0].origin_message_id == message_id
        ):
            return
        self._latest_messages[target] = message_id
        if current is not None:
            self._pending.pop(target)
            pending, timer = current
            timer.cancel()
            try:
                self._delete(pending)
            except sqlite3.Error:
                self._start_task(self._delete_cancelled(pending))
                raise

    def schedule(
        self,
        draft: FollowUpDraft,
        *,
        bot_id: str,
        user_id: str,
        persona_id: str,
        role_card_key: str,
        session_key: str,
        message_id: int,
        reply_completed_at: float,
    ) -> bool:
        target = bot_id, user_id
        if self._latest_messages.get(target) != message_id or target in self._pending:
            return False
        expires_at = reply_completed_at + MAX_DELAY_MINUTES * 60
        if self.clock() >= expires_at:
            return False
        # Allow the 60-minute option to start just inside the hard cutoff.
        due_at = min(reply_completed_at + draft.delay_minutes * 60, expires_at - 1)
        pending = PendingFollowUp(
            uuid4().hex, bot_id, user_id, persona_id, role_card_key, session_key,
            message_id, draft.message, due_at, expires_at,
        )
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection, connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS chat_follow_ups (
                    id TEXT NOT NULL,
                    bot_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    persona_id TEXT NOT NULL,
                    role_card_key TEXT NOT NULL,
                    session_key TEXT NOT NULL,
                    origin_message_id INTEGER NOT NULL,
                    message TEXT NOT NULL,
                    due_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (bot_id, user_id)
                )
            """)
            connection.execute("""
                INSERT INTO chat_follow_ups VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(bot_id, user_id) DO UPDATE SET
                    id = excluded.id, persona_id = excluded.persona_id,
                    role_card_key = excluded.role_card_key, session_key = excluded.session_key,
                    origin_message_id = excluded.origin_message_id,
                    message = excluded.message, due_at = excluded.due_at, expires_at = excluded.expires_at
            """, (pending.id, *pending.target, pending.persona_id, pending.role_card_key,
                  pending.session_key, pending.origin_message_id, pending.message, pending.due_at, pending.expires_at))
        self._start_timer(pending)
        self._recent_replies.pop(target, None)
        return True

    def is_current(self, pending: PendingFollowUp) -> bool:
        current = self._pending.get(pending.target)
        return current is not None and current[0] is pending

    def take(self, pending: PendingFollowUp) -> bool:
        if not self.is_current(pending):
            return False
        self._pending.pop(pending.target)
        # Consume before attempting QQ delivery. An ambiguous transport failure
        # must not cause a second copy to be sent on restart or reconnect.
        return self._delete(pending)

    def _delete(self, pending: PendingFollowUp) -> bool:
        with closing(self._connect()) as connection, connection:
            return connection.execute(
                "DELETE FROM chat_follow_ups WHERE bot_id = ? AND user_id = ? AND id = ?",
                (*pending.target, pending.id),
            ).rowcount == 1

    def _start_timer(self, pending: PendingFollowUp) -> None:
        self._pending[pending.target] = pending, self._start_task(self._run_timer(pending))

    def _start_task(self, work: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _delete_cancelled(self, pending: PendingFollowUp) -> None:
        while self.clock() < pending.expires_at:
            await asyncio.sleep(2)
            try:
                self._delete(pending)
                return
            except sqlite3.Error:
                continue

    async def _run_timer(self, pending: PendingFollowUp) -> None:
        try:
            while self.is_current(pending):
                now = self.clock()
                if now >= pending.expires_at:
                    self.take(pending)
                    return
                if now < pending.due_at:
                    await asyncio.sleep(min(pending.due_at - now, 60))
                    continue
                await self._deliver(pending)
                if self.is_current(pending):
                    await asyncio.sleep(max(0, min(2, pending.expires_at - self.clock())))
        except Exception as exc:
            if self.is_current(pending):
                self._pending.pop(pending.target)
            self._on_error(exc)
            if isinstance(exc, sqlite3.Error):
                await self._delete_cancelled(pending)
