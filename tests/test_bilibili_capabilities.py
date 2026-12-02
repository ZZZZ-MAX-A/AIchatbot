from __future__ import annotations

from contextlib import ExitStack
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest

from pure_ai_chat_loader import AI_CHAT_ROOT, ensure_ai_chat_packages, load_module
from src.bilibili_autobrowse import AutoBrowseStore
from src.bilibili_browser import profile_lock
from src.bilibili_connector import BilibiliBinding, BindingStore
from src.bilibili_history import HistoryScope
from src.bilibili_inbox import InboxStore
from src.bilibili_memory import mapping_data, pin_mapping, resolve_memory_scope


class BilibiliCapabilitiesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_ai_chat_packages()
        cls.module = load_module('src.plugins.ai_chat.bilibili_capabilities', AI_CHAT_ROOT / 'bilibili_capabilities.py')
        cls.scopes = load_module('src.plugins.ai_chat.persona_scope', AI_CHAT_ROOT / 'persona_scope.py')

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.home = self.root / 'bilibili'
        self.binding = BilibiliBinding('aike', 'aike', '101', '202')
        self.config = NS(bot_owner_qq='11111', persona_routing=self.scopes.PersonaRoutingSettings(
            bindings=(self.scopes.PersonaBinding('33333', 'aike', 'aike'),)))
        self.qq_scope = resolve_memory_scope(self.binding, self.config, self.root)
        self.scope = HistoryScope.from_mapping(mapping_data(self.binding, self.qq_scope))
        self.conversation = NS(chat_type='private', configuration_error='', bot_self_id='33333',
            persona_id='aike', role_card_key='aike', runtime_session_key=self.qq_scope.session)

    def bind(self):
        BindingStore(self.home / 'binding.json').save(self.binding)
        pin_mapping(self.binding, self.qq_scope, self.home / 'memory-binding.json')

    def build(self, **changes):
        return self.module.qq_bilibili_capabilities(self.config, **dict(
            conversation=self.conversation, owner_id='11111', root=self.root, home=self.home,
            now=datetime(2026, 10, 23, 5, 0, tzinfo=timezone.utc), **changes))

    def worker(self, *, inbox=False, phase='waiting', session_scope=None, **state):
        store = (InboxStore if inbox else AutoBrowseStore)(self.home, self.scope.key)
        store.update_state(run_id='synthetic-run', phase=phase, **state)
        store.session_path.write_text(json.dumps({'scope': session_scope or self.scope.key,
            'run_id': 'synthetic-run', 'pid': 123}), encoding='utf-8')
        return store

    def test_unbound_account_produces_no_context_or_files(self):
        text, status = self.build()
        self.assertEqual((text, status), ('', {'status': 'not_bound'}))
        self.assertFalse(self.home.exists())

    def test_bound_capabilities_exist_without_any_history_and_are_read_only(self):
        self.bind()
        before = {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob('*') if p.is_file()}
        text, status = self.build()
        self.assertEqual(status['status'], 'included')
        self.assertIn('同一个爱可', text)
        self.assertIn('收取并回复主人文字私聊', text)
        self.assertIn('浏览：已停止；私聊：已停止', text)
        self.assertIn('2026-10-23T13:00:00+08:00', text)
        self.assertIn('QQ是否能安排下次浏览，以本轮注册的工具为准', text)
        self.assertFalse(status['qq_direct_platform_tools_available'])
        self.assertEqual(status['qq_browse_intent_tools'], 'per_turn')
        self.assertEqual(before, {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob('*') if p.is_file()})
        self.assertFalse(self.qq_scope.database.exists())
        self.assertFalse((self.home / 'history.db').exists())

    def test_disabling_history_or_its_budget_does_not_remove_current_abilities(self):
        self.bind()
        self.config.bilibili_history_enabled = False
        self.config.bilibili_background_max_tokens = 0
        self.assertEqual(self.build()[1]['status'], 'included')

    def test_live_locks_and_matching_session_report_separate_current_worker_states(self):
        self.bind()
        browse = self.worker(phase='quiet_hours', send_enabled=True)
        inbox = self.worker(inbox=True, phase='backoff')
        with ExitStack() as stack:
            stack.enter_context(profile_lock(browse.lock_path))
            stack.enter_context(profile_lock(inbox.lock_path))
            text, status = self.build()
        self.assertEqual(status['browse'], {'state': 'quiet_hours', 'sharing': True})
        self.assertEqual(status['inbox'], {'state': 'backoff'})
        self.assertIn('处于浏览休息时段', text)
        self.assertIn('异常等待重查', text)
        self.assertIn('不保证网页登录当前有效', text)

    def test_old_state_without_live_lock_cannot_claim_worker_is_running(self):
        self.bind()
        self.worker(phase='browsing', send_enabled=True)
        text, status = self.build()
        self.assertEqual(status['browse'], {'state': 'stopped'})
        self.assertNotIn('正在浏览', text)

    def test_other_scope_or_corrupt_worker_metadata_cannot_leak_or_claim_availability(self):
        self.bind()
        self.worker(session_scope='b' * 64, phase='PRIVATE_STATE')
        (self.home / 'inbox-session.json').write_text('PRIVATE_CORRUPT_JSON', encoding='utf-8')
        text, status = self.build()
        self.assertEqual(status['browse'], {'state': 'unavailable'})
        self.assertEqual(status['inbox'], {'state': 'unavailable'})
        self.assertNotIn('PRIVATE_', text + json.dumps(status))

    def test_live_lock_with_different_run_identity_remains_unknown(self):
        self.bind()
        store = self.worker(phase='browsing')
        store.update_state(run_id='different-run')
        with profile_lock(store.lock_path):
            self.assertEqual(self.build()[1]['browse'], {'state': 'unavailable'})

    def test_only_the_bound_owner_and_matching_private_persona_get_capabilities(self):
        self.bind()
        for field, value in [('chat_type', 'group'), ('configuration_error', 'bad'), ('bot_self_id', 'other'),
                             ('persona_id', 'other'), ('role_card_key', 'other'), ('runtime_session_key', 'other')]:
            with self.subTest(field=field):
                conversation = NS(**{**vars(self.conversation), field: value})
                text, _ = self.module.qq_bilibili_capabilities(self.config, conversation=conversation,
                    owner_id='11111', root=self.root, home=self.home)
                self.assertEqual(text, '')
        text, _ = self.module.qq_bilibili_capabilities(self.config, conversation=self.conversation,
            owner_id='99999', root=self.root, home=self.home)
        self.assertEqual(text, '')

    def test_corrupt_history_does_not_remove_abilities_or_modify_history(self):
        self.bind()
        path = self.home / 'history.db'
        path.write_bytes(b'SYNTHETIC_CORRUPT_HISTORY')
        self.assertEqual(self.build()[1]['status'], 'included')
        self.assertEqual(path.read_bytes(), b'SYNTHETIC_CORRUPT_HISTORY')

    def test_changed_mapping_fails_closed(self):
        self.bind()
        path = self.home / 'memory-binding.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        data['qq_owner_uid'] = '99999'
        path.write_text(json.dumps(data), encoding='utf-8')
        self.assertEqual(self.build(), ('', {'status': 'unavailable'}))

    def test_capability_prompt_is_bounded_and_does_not_expose_account_identifiers(self):
        self.bind()
        text, _ = self.build()
        self.assertLessEqual((len(text.encode('utf-8')) + 2) // 3, 450)
        for private_value in ('11111', '33333', self.qq_scope.session, str(self.home)):
            self.assertNotIn(private_value, text)


if __name__ == '__main__':
    unittest.main()
