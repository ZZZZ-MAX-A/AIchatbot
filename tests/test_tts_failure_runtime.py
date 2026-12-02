from __future__ import annotations

import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from pure_ai_chat_loader import AI_CHAT_ROOT, ensure_ai_chat_packages, load_module


class Event:
    user_id = 456


class TtsFailureRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        ensure_ai_chat_packages()
        rate = load_module('src.plugins.ai_chat.tts_failure_rate_test', AI_CHAT_ROOT / 'rate_limit.py')
        rate._last_seen.clear()
        rate._pending.clear()
        graph = load_module('src.plugins.ai_chat.tts_failure_graph_test', AI_CHAT_ROOT / 'graph/voice.py')
        media = load_module('src.plugins.ai_chat.media_reliability', AI_CHAT_ROOT / 'media_reliability.py')
        self.ns = {
            'config': SimpleNamespace(tts_cooldown_seconds=20, tts_max_chars=260, tts_max_total_seconds=60),
            'is_owner': lambda cfg, event: True,
            'conversation_scope': lambda event: SimpleNamespace(runtime_session_key=getattr(event, 'scope', 'aike')),
            'rate_limit_remaining': rate.rate_limit_remaining,
            'reserve_rate_limit': rate.reserve_rate_limit,
            'release_rate_limit': rate.release_rate_limit,
            'commit_rate_limit': rate.commit_rate_limit,
            'tts_failure_code': media.tts_failure_code,
            'tts_enabled_for_event': lambda event: True,
            'adapt_speech_text': lambda text, **kw: SimpleNamespace(text=text, language='zh'),
            'tts_route_for_event': lambda event: ('test-voice', 'neutral'),
            'tts_trailing_noise_cleanup_for_event': lambda event: False,
            'request_tts': AsyncMock(return_value=SimpleNamespace(audio_path=Path('test.wav'), duration_seconds=1.0)),
            'PrivateMessageEvent': Event,
            'MessageSegment': SimpleNamespace(record=lambda path: path),
            'record_owner_interaction_success': Mock(),
            'VoiceMode': graph.VoiceMode,
            'VoiceState': graph.VoiceState,
            'VoiceGraphRunner': graph.VoiceGraphRunner,
            'log_ai_event_error': Mock(),
        }
        names = {'_tts_cooldown_key', 'check_tts_cooldown', 'reserve_tts_cooldown',
                 'release_tts_cooldown', 'commit_tts_cooldown', 'TtsCooldownError', 'TtsSendError',
                 'tts_limit_reply', 'tts_failure_reply', 'tts_text_limit', 'send_tts_record',
                 'voice_mode_from_intent', 'run_voice_graph_intent', 'finish_voice_graph_error'}
        tree = ast.parse((AI_CHAT_ROOT / '__init__.py').read_text(encoding='utf-8'))
        nodes = [ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)]
        nodes.extend(node for node in tree.body if getattr(node, 'name', '') in names)
        exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), '<tts-runtime>', 'exec'), self.ns)
        self.bot = SimpleNamespace(call_api=AsyncMock())
        self.event = Event()

    async def test_preflight_checks_and_overlong_text_never_consume_cooldown(self):
        self.assertTrue(self.ns['check_tts_cooldown'](self.event)[0])
        self.assertTrue(self.ns['check_tts_cooldown'](self.event)[0])
        with self.assertRaises(ValueError):
            await self.ns['send_tts_record'](self.bot, self.event, '长' * 261)
        self.ns['request_tts'].assert_not_called()
        self.assertTrue(self.ns['check_tts_cooldown'](self.event)[0])

    async def test_generation_failure_allows_immediate_retry_and_success_starts_cooldown(self):
        self.ns['request_tts'].side_effect = RuntimeError('provider_synthesis_failed')
        with self.assertRaises(RuntimeError):
            await self.ns['send_tts_record'](self.bot, self.event, '你好')
        self.assertTrue(self.ns['check_tts_cooldown'](self.event)[0])
        self.ns['request_tts'].side_effect = None
        await self.ns['send_tts_record'](self.bot, self.event, '你好')
        self.assertFalse(self.ns['check_tts_cooldown'](self.event)[0])
        self.event.scope = 'linyin'
        self.assertTrue(self.ns['check_tts_cooldown'](self.event)[0])

    async def test_send_failure_and_cancel_do_not_consume_cooldown(self):
        self.bot.call_api.side_effect = RuntimeError('qq failed')
        with self.assertRaises(self.ns['TtsSendError']):
            await self.ns['send_tts_record'](self.bot, self.event, '你好')
        self.assertTrue(self.ns['check_tts_cooldown'](self.event)[0])
        self.bot.call_api.side_effect = None
        self.ns['request_tts'].side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.ns['send_tts_record'](self.bot, self.event, '你好')
        self.assertTrue(self.ns['reserve_tts_cooldown'](self.event)[0])

    def test_failure_messages_explain_limits_and_specific_reason_without_secrets(self):
        for code, phrase in [('request_timeout', '超时'), ('provider_rate_limited', '限流'),
                             ('provider_synthesis_failed', '云端合成请求失败'),
                             ('authorization_failed', '授权失败')]:
            reply = self.ns['tts_failure_reply'](RuntimeError(code + ' api_key=sk-test-secret'))
            self.assertIn(phrase, reply)
            self.assertIn('260', reply)
            self.assertIn('60', reply)
            self.assertIn('失败不计入', reply)
            self.assertNotIn('secret', reply)
        self.assertIn('超过 60 秒', self.ns['tts_failure_reply'](RuntimeError('audio_too_long')))

    async def test_graph_failure_does_not_block_retry_or_other_persona(self):
        intent = SimpleNamespace(type=self.ns['VoiceMode'].DIRECT_TEXT, text='你好',
                                 refresh_cache=False, semantic_goal='', preserve_original=False, language='zh')
        matcher = SimpleNamespace(finish=AsyncMock())
        self.ns['request_tts'].side_effect = RuntimeError('provider_synthesis_failed')
        await self.ns['run_voice_graph_intent'](self.bot, self.event, matcher, intent)
        self.assertIn('云端合成请求失败', matcher.finish.call_args.args[0])
        self.assertTrue(self.ns['check_tts_cooldown'](self.event)[0])
        self.ns['request_tts'].side_effect = None
        await self.ns['run_voice_graph_intent'](self.bot, self.event, matcher, intent)
        self.assertFalse(self.ns['check_tts_cooldown'](self.event)[0])

    async def test_graph_cancellation_releases_pending_generation(self):
        intent = SimpleNamespace(type=self.ns['VoiceMode'].DIRECT_TEXT, text='你好',
                                 refresh_cache=False, semantic_goal='', preserve_original=False, language='zh')
        self.ns['request_tts'].side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.ns['run_voice_graph_intent'](self.bot, self.event,
                                                   SimpleNamespace(finish=AsyncMock()), intent)
        self.assertTrue(self.ns['reserve_tts_cooldown'](self.event)[0])


if __name__ == '__main__':
    unittest.main()
