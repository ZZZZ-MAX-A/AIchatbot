from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest

from src.bilibili_intents import BrowseIntentStore, TTL_SECONDS, public_topic
from src.bilibili_browse import preview
import test_bilibili_browse as fixtures


class BrowseIntentQueueTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.store = BrowseIntentStore(self.home, 'scope-a')

    def add(self, topic='猫咪日常', source='aike', now=1000, **kwargs):
        return self.store.arrange(topic, '最近聊到了这个公开话题', source, now=now, **kwargs)

    def test_pending_reads_do_not_create_database_or_qq_memory(self):
        self.assertEqual(self.store.pending(now=1000), [])
        self.assertEqual(list(self.home.iterdir()), [])

    def test_owner_priority_and_scope_isolation(self):
        first = self.add()
        second = self.add('番剧解说', 'owner', now=1001)
        self.assertEqual([r['id'] for r in self.store.pending(now=1002)], [second['intent_id'], first['intent_id']])
        self.assertEqual(BrowseIntentStore(self.home, 'other').pending(now=1002), [])
        self.assertEqual(BrowseIntentStore(self.home, 'other').cancel(first['intent_id'], now=1002)['status'], 'not_found')

    def test_limit_and_similar_topic_merge_and_owner_cannot_be_downgraded(self):
        first = self.add('猫咪日常', 'owner')
        self.add('番剧推荐')
        self.add('生活记录')
        self.assertEqual(self.add('音乐鉴赏')['status'], 'queue_full')
        self.assertEqual(self.add('猫咪日常！', 'owner')['status'], 'merged')
        self.assertEqual(self.add('猫咪日常', 'aike')['status'], 'already_pending')
        self.assertEqual(len(self.store.pending(now=1001)), 3)
        self.assertEqual(self.store.pending(now=1001)[0]['id'], first['intent_id'])

    def test_semantic_merge_uses_snapshot_id_and_does_not_add_slot(self):
        first = self.add('猫咪')
        result = self.add('宠物猫的生活', 'owner', intent_id=first['intent_id'])
        self.assertEqual(result['status'], 'merged')
        pending = self.store.pending(now=1001)
        self.assertEqual(len(pending), 1)
        self.assertEqual((pending[0]['topic'], pending[0]['source'], pending[0]['version']), ('宠物猫的生活', 'owner', 2))

    def test_expiration_cancel_and_stale_id(self):
        first = self.add()
        self.assertEqual(self.store.pending(now=1000 + TTL_SECONDS), [])
        self.assertEqual(self.add(intent_id=first['intent_id'], now=1000 + TTL_SECONDS)['status'], 'not_found')
        second = self.add(now=1000 + TTL_SECONDS)
        self.assertEqual(self.store.cancel(second['intent_id'], now=1001 + TTL_SECONDS)['status'], 'cancelled')
        self.assertEqual(self.store.pending(now=1002 + TTL_SECONDS), [])

    def test_parallel_qq_requests_cannot_overfill_queue(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda n: self.add(f'公开话题{chr(65+n)}'), range(8)))
        self.assertEqual(len(self.store.pending(now=1001)), 3)

    def test_search_terms_reject_private_payloads_and_urls(self):
        for value in ('https://example.test', 'QQ123456789', 'SESSDATA secret', 'x' * 49, '猫\n咪', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                public_topic(value)

    def understood_report(self):
        fixture = fixtures.BrowseTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.tearDown)
        report = preview(fixture.browser, fixtures.BINDING, fixtures.FakeModel(), max_selected=1)
        task = self.add('测试主题')
        intent = self.store.pending(now=1001)[0]
        report['browse_intent'] = {'id': task['intent_id']}
        report['results'][0]['intent_match'] = True
        return intent, report

    def test_only_understood_matching_content_completes_even_without_share(self):
        intent, report = self.understood_report()
        result = report['results'][0]
        result.update(status='not_recommended', eligible_to_share=False)
        result['summary']['worth_sharing'] = False
        self.assertEqual(self.store.complete(intent, report, now=1001)['status'], 'completed')
        self.assertEqual(self.store.pending(now=1001), [])
        self.assertEqual(report['messages_sent'], 0)

    def test_search_metadata_unrelated_or_failed_understanding_never_completes(self):
        intent, report = self.understood_report()
        for status, match in [('metadata_only', True), ('summary_error', True), ('summarized', False)]:
            report['results'][0].update(status=status, intent_match=match)
            self.assertEqual(self.store.complete(intent, report, now=1001)['status'], 'pending')
        self.assertEqual(len(self.store.pending(now=1001)), 1)

    def test_cancelled_or_updated_during_browsing_cannot_be_completed(self):
        intent, report = self.understood_report()
        self.add('测试主题', 'owner', now=1001, intent_id=intent['id'])
        self.assertEqual(self.store.complete(intent, report, now=1002)['status'], 'invalidated')
        self.store.cancel(intent['id'], now=1003)
        self.assertEqual(self.store.complete(intent, report, now=1004)['status'], 'invalidated')

    def test_invalid_evidence_cannot_mark_complete(self):
        intent, report = self.understood_report()
        report['results'][0]['summary']['claims'][0]['quote'] = '不存在的字幕原文'
        with self.assertRaises(Exception):
            self.store.complete(intent, report, now=1001)
        self.assertEqual(len(self.store.pending(now=1001)), 1)


if __name__ == '__main__':
    unittest.main()
