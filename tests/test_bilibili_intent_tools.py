from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace as NS
import unittest

from pure_ai_chat_loader import AI_CHAT_ROOT, ensure_ai_chat_packages, load_module
import test_bilibili_capabilities as identities


class BrowseIntentToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        identities.BilibiliCapabilitiesTests.setUpClass()
        ensure_ai_chat_packages()
        cls.module = load_module('src.plugins.ai_chat.bilibili_intent_tools', AI_CHAT_ROOT / 'bilibili_intent_tools.py')

    def setUp(self):
        self.fixture = identities.BilibiliCapabilitiesTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.bind()

    def build(self, **kwargs):
        f = self.fixture
        return self.module.qq_bilibili_intent_tools(f.config, **{
            'conversation': f.conversation, 'owner_id': '11111', 'root': f.root, 'home': f.home, **kwargs})

    def test_other_user_group_persona_and_qq_bot_cannot_get_tools(self):
        for field, value in [('chat_type', 'group'), ('configuration_error', 'bad'), ('bot_self_id', 'other'),
                             ('persona_id', 'other'), ('role_card_key', 'other'), ('runtime_session_key', 'other')]:
            conversation = NS(**{**vars(self.fixture.conversation), field: value})
            self.assertIsNone(self.build(conversation=conversation))
        self.assertIsNone(self.build(owner_id='99999'))
        self.assertIsNone(self.build(role_card_key='other-persona'))
        self.assertFalse((self.fixture.home / 'browse-intents.sqlite3').exists())

    def test_arrange_cancel_and_snapshot_are_real_to_do_not_qq_history(self):
        tools = self.build()
        result = tools.execute({'action': 'arrange', 'topic': '猫咪日常', 'reason': '想找可爱的猫咪', 'source': 'aike'})
        self.assertEqual(result['status'], 'queued')
        self.assertFalse(result['immediate_browse'])
        self.assertFalse(result['message_sent'])
        snapshot = self.build().context
        self.assertIn(result['intent_id'], snapshot)
        self.assertIn('猫咪日常', snapshot)
        self.assertEqual(tools.execute({'action': 'cancel', 'intent_id': result['intent_id']})['status'], 'cancelled')
        self.assertFalse(self.fixture.qq_scope.database.exists())
        self.assertFalse((self.fixture.home / 'history.db').exists())

    def test_changed_binding_after_tool_exposure_rejects_execution(self):
        tools = self.build()
        (self.fixture.home / 'memory-binding.json').write_text('{}', encoding='utf-8')
        self.assertEqual(tools.execute({'action': 'arrange', 'topic': '猫咪', 'reason': '兴趣', 'source': 'aike'})['status'],
                         'identity_changed')
        self.assertFalse(tools.store.path.exists())

    def test_invalid_arguments_fail_without_private_error_text(self):
        tools = self.build()
        for args in ([], {'action': 'send'}, {'action': 'cancel'},
                     {'action': 'arrange', 'topic': 'QQ123456789', 'source': 'owner', 'reason': 'x'},
                     {'action': 'arrange', 'topic': '猫咪', 'source': 'owner', 'reason': 'x', 'owner_uid': 'other'}):
            self.assertEqual(tools.execute(args)['status'], 'invalid_arguments')
        self.assertFalse(tools.store.path.exists())

    def test_read_context_is_bounded_when_queue_full(self):
        tools = self.build()
        for topic in ['猫咪日常', '番剧推荐', '生活记录']:
            tools.execute({'action': 'arrange', 'topic': topic, 'reason': 'PRIVATE_REASON', 'source': 'owner'})
        context = self.build().context
        self.assertNotIn('PRIVATE_REASON', context)
        self.assertLess(len(context), 1600)


if __name__ == '__main__':
    unittest.main()
