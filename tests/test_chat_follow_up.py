from __future__ import annotations

import asyncio
from contextlib import closing, nullcontext
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from pure_ai_chat_loader import AI_CHAT_ROOT, ensure_ai_chat_packages, load_module
from test_chat_time_reunion_runtime import plugin_functions


class ChatFollowUpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        ensure_ai_chat_packages()
        self.module = load_module("src.plugins.ai_chat.chat_follow_up", AI_CHAT_ROOT / "chat_follow_up.py")
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / "follow-ups.db"
        self.now = 1000.0
        self.delivered = []
        self.on_error = Mock()
        self.runtime = self.new_runtime()

    def new_runtime(self):
        async def deliver(pending):
            if runtime.take(pending):
                self.delivered.append((pending.target, pending.message))

        runtime = self.module.ChatFollowUps(self.path, deliver, on_error=self.on_error, clock=lambda: self.now)
        self.addAsyncCleanup(runtime.stop)
        return runtime

    def schedule(self, *, bot="10001", delay=1, reply_completed_at=None, message_id=10):
        return self.runtime.schedule(
            self.module.FollowUpDraft(delay, "测试跑得怎么样？"),
            bot_id=bot, user_id="20001", persona_id="aike", role_card_key="aike",
            session_key="private:20001", message_id=message_id,
            reply_completed_at=self.now if reply_completed_at is None else reply_completed_at,
        )

    def test_tool_validates_arguments_and_accepts_only_one_draft(self):
        tool = self.module.FollowUpTools()
        for delay in (0, 61, -1, True, 1.5, "10"):
            self.assertEqual(tool.execute({"delay_minutes": delay, "message": "稍后问"})["status"], "invalid_arguments")
        for message in (" ", 8, "文" * 201):
            self.assertEqual(tool.execute({"delay_minutes": 60, "message": message})["status"], "invalid_arguments")
        self.assertEqual(tool.execute({"delay_minutes": 60, "message": " 稍后问 "})["status"], "prepared")
        self.assertEqual(tool.execute({"delay_minutes": 10, "message": "第二条"})["status"], "already_prepared")
        self.assertEqual(tool.draft.message, "稍后问")
        self.assertFalse(self.path.exists())

    def test_requires_two_recent_completed_replies_in_the_same_private_chat(self):
        target = "10001", "20001"
        self.runtime.observe_message(*target, 10)
        self.runtime.record_reply(target, 8, self.now - 20)
        self.assertFalse(self.runtime.is_active_chat(target, 10))
        self.runtime.record_reply(target, 9, self.now - 10)
        self.assertTrue(self.runtime.is_active_chat(target, 10))
        self.assertFalse(self.runtime.is_active_chat(("10002", "20001"), 10))
        self.now += self.module.ACTIVE_CHAT_GAP_SECONDS + 1
        self.assertFalse(self.runtime.is_active_chat(target, 10))

    async def test_message_arriving_during_the_reply_blocks_old_draft(self):
        self.runtime.observe_message("10001", "20001", 10)
        self.runtime.observe_message("10001", "20001", 11)
        self.assertFalse(self.schedule(message_id=10))
        self.assertFalse(self.path.exists())

    async def test_any_new_message_cancels_only_its_own_account_and_survives_restart(self):
        for bot in ("10001", "10002"):
            self.runtime.observe_message(bot, "20001", 10)
            self.assertTrue(self.schedule(bot=bot))
        self.runtime.observe_message("10001", "20001", 11)
        self.assertFalse(self.schedule())
        self.assertFalse(self.schedule(bot="10002"))
        await self.runtime.stop()
        self.now += 60
        self.runtime = self.new_runtime()
        await self.runtime.restore()
        await asyncio.sleep(0)
        self.assertEqual(self.delivered, [(("10002", "20001"), "测试跑得怎么样？")])
        await self.runtime.restore()
        await asyncio.sleep(0)
        self.assertEqual(len(self.delivered), 1)

    async def test_one_hour_limit_applies_to_recovery_and_begins_at_reply_completion(self):
        self.runtime.observe_message("10001", "20001", 10)
        self.assertTrue(self.schedule(delay=60))
        with closing(sqlite3.connect(self.path)) as connection:
            due_at, expires_at = connection.execute("SELECT due_at, expires_at FROM chat_follow_ups").fetchone()
        self.assertGreaterEqual(due_at, self.now + 3599)
        self.assertEqual(expires_at, self.now + 3600)
        await self.runtime.stop()
        self.now = expires_at
        self.runtime = self.new_runtime()
        await self.runtime.restore()
        await asyncio.sleep(0)
        self.assertEqual(self.delivered, [])
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM chat_follow_ups").fetchone()[0], 0)

    async def test_due_content_is_delivered_once_without_another_reply(self):
        self.runtime.observe_message("10001", "20001", 10)
        self.assertTrue(self.schedule(reply_completed_at=self.now - 60))
        self.assertEqual(self.delivered, [])
        await asyncio.sleep(0)
        self.assertEqual(self.delivered, [(('10001', '20001'), '测试跑得怎么样？')])
        self.on_error.assert_not_called()

    async def test_qq_send_appends_an_assistant_message_only_after_confirmation(self):
        target = "10001", "20001"
        locks = {}
        scope = SimpleNamespace(
            configuration_error="", persona_id="aike", role_card_key="aike", runtime_session_key="private:20001",
            routing_v2_active=False, memory_v2_active=False,
        )
        append_message = Mock()

        class Bot:
            call_api = AsyncMock()

        bot = Bot()
        namespace = plugin_functions({"deliver_chat_follow_up", "cancel_chat_follow_up_on_private_message"}, {
            "owner_interaction_lock_key": lambda bot_id, user_id: f"interaction:{bot_id}:{user_id}",
            "session_lock": lambda key: locks.setdefault(key, asyncio.Lock()),
            "_chat_follow_ups": self.runtime, "event_preprocessor": lambda function: function,
            "is_owner": lambda config, event: str(event.user_id) == config.bot_owner_qq,
            "user_id": lambda event: str(event.user_id),
            "resolve_qq_conversation": Mock(return_value=scope),
            "config": SimpleNamespace(enable_private_chat=True, bot_owner_qq=target[1]),
            "current_access": lambda: SimpleNamespace(user_blacklist=set()),
            "get_bot": Mock(return_value=bot), "Bot": Bot,
            "MessageSegment": SimpleNamespace(text=lambda text: {"text": text}),
            "datetime": datetime, "timezone": timezone, "nullcontext": nullcontext,
            "append_message": append_message,
        })
        deliver = namespace["deliver_chat_follow_up"]
        observe = namespace["cancel_chat_follow_up_on_private_message"]
        self.runtime._deliver = deliver
        event = SimpleNamespace(self_id=10001, user_id=20001, message_id=10)
        await observe(event)
        self.assertTrue(self.schedule(reply_completed_at=self.now - 60))
        await asyncio.sleep(0)
        bot.call_api.assert_awaited_once_with("send_private_msg", user_id=20001, message={"text": "测试跑得怎么样？"})
        self.assertEqual(append_message.call_args.args, ("private:20001", "assistant", "测试跑得怎么样？", "private", "20001"))
        self.assertIn("delivered_at", append_message.call_args.kwargs)

        event.message_id = 11
        await observe(event)
        bot.call_api.side_effect = RuntimeError("transport failed")
        self.assertTrue(self.schedule(message_id=11, reply_completed_at=self.now - 60))
        await asyncio.sleep(0)
        append_message.assert_called_once()
        self.on_error.assert_called_once()
        await self.runtime.restore()
        await asyncio.sleep(0)
        self.assertEqual(bot.call_api.await_count, 2)

        event.message_id = 12
        await observe(event)
        self.assertTrue(self.schedule(message_id=12))
        event.message_id = 13
        await observe(event)
        await asyncio.sleep(0)
        self.assertEqual(bot.call_api.await_count, 2)
