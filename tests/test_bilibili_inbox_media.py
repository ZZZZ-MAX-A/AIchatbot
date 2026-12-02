from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, patch

import httpx
from PIL import Image

from src.bilibili_connector import BilibiliBinding, BilibiliConnectorError
from src.bilibili_browser import BrowserCommandError
from src.bilibili_diagnostics import DiagnosticLog
from src.bilibili_history import HistoryScope
from src.bilibili_inbox_media import (
    MAX_IMAGE_DOWNLOAD, load_owner_images, normalize_media, read_owner_video,
    resolve_video_ref, safe_image_url, text_video_refs, video_failure_explanation, reply_with_video_failures,
)
from src.bilibili_persona import PersonaModel
from src.bilibili_visual import validate_owner_images
from test_bilibili_visual import VIDEO, summary, visual_fixture

BV = VIDEO["bvid"]
BINDING = BilibiliBinding("aike", "aike", "101", "202")
IMAGE_URL = "https://message.biliimg.com/bfs/im_new/synthetic-test.jpg"
HTTP_CLIENT = httpx.Client


def picture(*, animated=False):
    data = io.BytesIO()
    first = Image.new("RGB", (832, 832), "red")
    if animated:
        first.save(data, format="GIF", save_all=True, append_images=[Image.new("RGB", (832, 832), "blue")], duration=100, loop=0)
    else:
        first.save(data, format="JPEG")
    return data.getvalue()


class InboxMediaTests(unittest.TestCase):
    def test_failure_causes_distinguish_resolve_session_source_summary_and_quote(self):
        for result, expected in [
            ({"failure_code":"owner_video_resolve_failed"}, "解析视频卡片或链接"),
            ({"failure_code":"owner_video_session_failed"}, "连接专用浏览器"),
            ({"status":"metadata_only"}, "只取得视频标题或简介"),
            ({"status":"source_error"}, "内容来源读取失败"),
            ({"failure_code":"model_request_failed"}, "模型请求或返回结果异常"),
            ({"failure_code":"subtitle_quote_invalid"}, "格式合格"),
            ({"failure_code":"subtitle_segment_unknown"}, "不存在的字幕或语音转写段落"),
            ({"status":"summary_error", "source_status":"available"}, "内容或格式校验"),
            ({"failure_code":"unexpected-private-detail"}, "具体原因尚未定位"),
        ]:
            with self.subTest(result=result):
                explanation = video_failure_explanation(result)
                self.assertIn(expected, explanation)
                self.assertIn("本次处理已结束", explanation)
                self.assertNotIn("unexpected-private-detail", explanation)
        self.assertEqual(video_failure_explanation({"status":"summarized"}), "")

    def test_failure_notice_preserves_normal_answer_and_stays_inside_delivery_limit(self):
        failure = [{"status":"summary_error", "failure_code":"subtitle_quote_mismatch"}]
        reply = reply_with_video_failures("你说的那句我记得啦。", failure)
        self.assertTrue(reply.startswith("你说的那句我记得啦。\n"))
        self.assertIn("原文对不上", reply)
        reply = reply_with_video_failures("字" * 300, failure)
        self.assertLessEqual(len(reply), 300)
        self.assertIn("原文对不上", reply)
        self.assertEqual(reply_with_video_failures("自然感想", [{"status":"summarized"}]), "自然感想")

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)

    def network(self, handler):
        return patch("src.bilibili_inbox_media.httpx.Client", side_effect=lambda **kwargs:
                     HTTP_CLIENT(transport=httpx.MockTransport(handler), **kwargs))

    def test_video_card_uses_platform_bv_not_title_or_cover_as_evidence(self):
        result = normalize_media(7, {"source": 5, "bvid": BV, "id": 123, "title": "private-title",
                                     "thumb": "https://outside.test/fake.jpg"})
        self.assertEqual(result["videos"], [{"bvid": BV}])
        self.assertIn(BV, result["media_text"])
        self.assertNotIn("private-title", json.dumps(result))
        self.assertNotIn("outside", json.dumps(result))
        self.assertEqual(normalize_media(7, {"source": 1, "bvid": BV}), {})
        self.assertEqual(normalize_media(7, {"source": 5, "id": True}), {})
        self.assertEqual(normalize_media(7, {"source": 5, "id": 123})["videos"], [{"aid": 123}])

    def test_text_bv_and_short_link_dedup_with_external_urls_rejected(self):
        refs = text_video_refs(f"看看 https://www.bilibili.com/video/{BV}?share_source=copy {BV} https://b23.tv/AbCdEf")
        self.assertEqual(refs, [{"bvid": BV}, {"short_url": "https://b23.tv/AbCdEf"}])
        for url in (f"https://outside.test/video/{BV}", f"https://www.bilibili.com.evil.test/video/{BV}",
                    f"https://user@www.bilibili.com/video/{BV}", f"https://www.bilibili.com:444/video/{BV}"):
            with self.subTest(url=url):
                self.assertEqual(text_video_refs(url), [])

    def test_native_emote_is_preserved_and_not_invented_from_arbitrary_brackets(self):
        result = normalize_media(1, {"content": "给你[脱单doge]"})
        self.assertEqual(result["emotes"], ["[脱单doge]"])
        self.assertEqual(normalize_media(1, {"content": "[unverified]"}), {})

    def test_image_urls_allow_only_pinned_https_cdn_without_credentials_or_redirects(self):
        self.assertEqual(safe_image_url(IMAGE_URL), IMAGE_URL)
        self.assertEqual(safe_image_url("//i0.hdslb.com/bfs/emote/test.png"), "https://i0.hdslb.com/bfs/emote/test.png")
        for url in ("http://message.biliimg.com/bfs/a.jpg", "https://message.biliimg.com.evil.test/bfs/a.jpg",
                    "https://outside.test/bfs/a.jpg", "https://127.0.0.1/bfs/a.jpg",
                    "https://user:pass@message.biliimg.com/bfs/a.jpg", "https://message.biliimg.com:444/bfs/a.jpg",
                    "https://message.biliimg.com/other/a.jpg", IMAGE_URL + "#fragment", IMAGE_URL + "\n"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                safe_image_url(url)
        self.assertEqual(normalize_media(2, {"url": "https://outside.test/secret"}), {})
        self.assertIn("image", normalize_media(6, {"url": IMAGE_URL}))

    def test_short_links_are_resolved_without_cookies_or_following_an_external_target(self):
        seen = []
        def handler(request):
            seen.append(request)
            self.assertNotIn("cookie", request.headers)
            self.assertNotIn("authorization", request.headers)
            return httpx.Response(302, headers={"location": f"https://www.bilibili.com/video/{BV}?source=share"})
        with self.network(handler):
            self.assertEqual(resolve_video_ref({"short_url": "https://b23.tv/AbCdEf"}), {"bvid": BV})
        self.assertEqual(len(seen), 1)
        with self.network(lambda request: httpx.Response(302, headers={"location": "https://outside.test/private"})):
            with self.assertRaises(BilibiliConnectorError):
                resolve_video_ref({"short_url": "https://b23.tv/AbCdEf"})

    def test_owner_images_are_resized_bound_and_never_return_source_urls(self):
        seen = []
        def handler(request):
            seen.append(request)
            self.assertNotIn("cookie", request.headers)
            self.assertNotIn("authorization", request.headers)
            self.assertEqual(request.headers["referer"], "https://message.bilibili.com/")
            return httpx.Response(200, content=picture())
        with self.network(handler):
            images, evidence, status = load_owner_images([{"image": {"url": IMAGE_URL}, "unavailable": False}])
        self.assertEqual(len(seen), 1)
        self.assertEqual(status, [{"message_index": 1, "status": "attached", "id": "I1"}])
        self.assertEqual((evidence[0]["width"], evidence[0]["height"]), (640, 640))
        self.assertEqual(len(validate_owner_images(images, evidence)), 2)
        self.assertNotIn(IMAGE_URL, json.dumps([images, evidence, status]))
        self.assertEqual(list(self.home.iterdir()), [])

    def test_native_user_agent_is_read_without_tabs_cookies_or_window_activation(self):
        manager = MagicMock()
        browser = MagicMock()
        browser.call.return_value = {"userAgent":"SYNTHETIC_NATIVE_BROWSER"}
        @contextmanager
        def no_lock(*args, **kwargs):
            yield
        seen=[]
        def handler(request):
            seen.append(request)
            self.assertEqual(request.headers["User-Agent"],"SYNTHETIC_NATIVE_BROWSER")
            self.assertEqual(request.headers["Referer"],"https://message.bilibili.com/")
            self.assertNotIn("cookie",request.headers)
            return httpx.Response(200,content=picture())
        with patch("src.bilibili_browser.PersistentBrowser",return_value=manager), \
             patch("src.bilibili_browser.BrowserCDP") as connection, \
             patch("src.bilibili_browser.controller_lock",side_effect=no_lock), self.network(handler):
            connection.return_value.__enter__.return_value=browser
            images,_,status=load_owner_images([{"image":{"url":IMAGE_URL}}],binding=BINDING,home=self.home)
        browser.call.assert_called_once_with("Browser.getVersion")
        manager.open.assert_not_called()
        self.assertEqual(len(images),1)
        self.assertEqual(status[0]["status"],"attached")

    def test_image_caps_revocations_and_animated_first_frame_are_explicit(self):
        messages = [{"image": {"url": IMAGE_URL}} for _ in range(3)]
        messages.insert(0, {"image": {"url": IMAGE_URL}, "unavailable": True})
        with self.network(lambda request: httpx.Response(200, content=picture(animated=True))):
            images, evidence, status = load_owner_images(messages)
        self.assertEqual(len(images), 2)
        self.assertTrue(all(f["first_frame_only"] for f in evidence))
        self.assertEqual(status[-1], {"message_index": 4, "status": "deferred"})
        self.assertNotIn(1, [s["message_index"] for s in status])

    def test_rejected_corrupt_oversized_or_redirected_images_have_fixed_diagnostics(self):
        cases = [(302, b"", "image_http_rejected"), (403, b"private-body", "image_http_rejected"),
                 (200, b"not-an-image", "image_decode_invalid"),
                 (200, b"x" * (MAX_IMAGE_DOWNLOAD + 1), "image_download_too_large")]
        for code, content, expected in cases:
            with self.subTest(code=code, expected=expected), self.network(lambda r: httpx.Response(code, content=content)):
                images, evidence, status = load_owner_images([{"image": {"url": IMAGE_URL}}])
            self.assertEqual((images, evidence), ([], []))
            self.assertEqual(status[0]["failure_code"], expected)
            self.assertNotIn("private-body", json.dumps(status))

    def test_owner_image_pixel_binding_rejects_changes_missing_images_and_wrong_indices(self):
        with self.network(lambda r: httpx.Response(200, content=picture())):
            images, evidence, _ = load_owner_images([{"image": {"url": IMAGE_URL}}])
        for patch_fact in ({"sha256": "a" * 64}, {"id": "I2"}, {"message_index": 0}, {"width": 10}):
            facts = [{**evidence[0], **patch_fact}]
            with self.subTest(patch=patch_fact), self.assertRaises(BilibiliConnectorError):
                validate_owner_images(images, facts)
        with self.assertRaises(BilibiliConnectorError):
            validate_owner_images([], evidence)

    def test_actual_reply_request_contains_image_blocks_and_logs_only_usage(self):
        with self.network(lambda r: httpx.Response(200, content=picture())):
            images, evidence, _ = load_owner_images([{"image": {"url": IMAGE_URL}}])
        create = MagicMock(return_value=NS(choices=[NS(finish_reason="stop", message=NS(content='{"reply":"合成图片回复"}'))],
                                          usage=NS(prompt_tokens=20, completion_tokens=10, total_tokens=30)))
        sdk = NS(chat=NS(completions=NS(create=create)))
        model = PersonaModel("synthetic-role", NS(model="synthetic-vision"), False, client=sdk)
        model.ask("reply", {"owner_image_evidence": evidence}, images=images)
        blocks = create.call_args.kwargs["messages"][-1]["content"]
        self.assertEqual(blocks[-1]["type"], "image_url")
        self.assertEqual(model.usage[0]["image_count"], 1)
        self.assertNotIn("data:image", json.dumps(model.usage))
        self.assertNotIn(IMAGE_URL, json.dumps(model.usage))

    def test_owner_video_uses_one_grounded_summary_no_selection_or_sharing(self):
        evidence, images = visual_fixture()
        browser = MagicMock(diagnostics=DiagnosticLog(self.home / "logs"))
        browser.detail.return_value = deepcopy(VIDEO)
        browser.evidence.return_value = evidence
        browser.visual_images = images
        model = MagicMock(model="synthetic-model", usage=[])
        rejected = summary()
        rejected["worth_sharing"] = False
        def ask(task, data, **kwargs):
            model.usage.append({"task": task, "total_tokens": 50})
            return rejected
        model.ask.side_effect = ask
        @contextmanager
        def client(*args, **kwargs):
            yield browser
        with patch("src.bilibili_browser_browse.browser_browse_client", side_effect=client), \
             patch("src.bilibili_browser.PersistentBrowser") as manager:
            result = read_owner_video(BINDING, self.home, model, {"bvid": BV}, scope=HistoryScope("a" * 64))
        manager.return_value.open.assert_not_called()
        browser.discover.assert_not_called()
        browser.account_client.send_private_message.assert_not_called()
        self.assertEqual(model.ask.call_count, 1)
        self.assertEqual(model.ask.call_args.args[0], "summarize")
        self.assertEqual(result["status"], "not_recommended")
        self.assertEqual(result["claims"], rejected["claims"])
        self.assertFalse(result["audio_reviewed"])
        self.assertEqual(browser.visual_images, [])
        report = json.loads(next((self.home / "previews").glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(report["trigger"], "owner_message")
        self.assertEqual(report["messages_sent"], 0)
        self.assertEqual(report["daily_note"]["accepted_results"], 1)
        self.assertNotIn("data:image", json.dumps(report))

    def test_early_browser_failure_leaves_safe_trace_without_model_or_private_error(self):
        model = MagicMock()
        @contextmanager
        def broken(*args, **kwargs):
            raise BrowserCommandError("Page.navigate", "timeout", -32000)
            yield
        with patch("src.bilibili_browser_browse.browser_browse_client", side_effect=broken):
            result = read_owner_video(BINDING, self.home, model, {"bvid": BV})
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(result["failure_code"], "owner_video_session_failed")
        model.ask.assert_not_called()
        logs = list((self.home / "logs").glob("*.jsonl"))
        self.assertEqual(len(logs), 1)
        rows = [json.loads(line) for line in logs[0].read_text(encoding="utf-8").splitlines()]
        failed = next(row for row in rows if row["event"] == "validation_failed")
        self.assertEqual(failed["trace_id"], result["trace_id"])
        self.assertEqual((failed["cdp_method"], failed["cdp_failure"], failed["cdp_code"]),
                         ("Page.navigate", "timeout", -32000))

    def test_comic_contrast_uses_verified_source_and_preserves_grounded_claims(self):
        evidence, images = visual_fixture(subtitles=True)
        evidence["segments"][0]["text"] = "我正在进行非常严肃的科学研究"
        browser = MagicMock(diagnostics=DiagnosticLog(self.home / "logs"))
        browser.detail.return_value = deepcopy(VIDEO)
        browser.evidence.return_value = evidence
        browser.visual_images = images
        response = {**summary(), "alignment_reason": "素材来自已核对视频；严肃旁白与色块画面有反差",
                    "claims": [{"text": "旁白声称正在进行严肃研究", "segment_id": "S1", "quote": "非常严肃的科学研究"},
                               {"text": "抽帧里有蓝色和黄色区域", "frame_ids": ["P1F1"]}]}
        model = MagicMock(model="synthetic-model", usage=[])
        model.ask.return_value = response
        @contextmanager
        def client(*args, **kwargs):
            yield browser
        with patch("src.bilibili_browser_browse.browser_browse_client", side_effect=client):
            result = read_owner_video(BINDING, self.home, model, {"bvid": BV})
        self.assertEqual(result["status"], "summarized")
        self.assertEqual(len(result["claims"]), 2)
        checks = model.ask.call_args.args[1]["source_verification"]
        self.assertTrue(checks["video_and_pages_verified"])
        self.assertFalse(checks["semantic_agreement_required"])
        self.assertEqual(model.ask.call_count, 1)
        browser.account_client.send_private_message.assert_not_called()

    def test_rejected_understanding_is_not_reported_as_failed_media_read(self):
        for alignment in ("uncertain", "mismatch"):
            evidence, images = visual_fixture()
            browser = MagicMock(diagnostics=DiagnosticLog(self.home / "logs"))
            browser.detail.return_value = deepcopy(VIDEO)
            browser.evidence.return_value = evidence
            browser.visual_images = images
            model = MagicMock(model="synthetic-model", usage=[])
            # Invalid combination remains rejected; never relabel it consistent.
            model.ask.return_value = {**summary(), "content_alignment": alignment}
            @contextmanager
            def client(*args, **kwargs):
                yield browser
            with self.subTest(alignment=alignment), \
                 patch("src.bilibili_browser_browse.browser_browse_client", side_effect=client):
                result = read_owner_video(BINDING, self.home, model, {"bvid": BV})
            self.assertEqual(result["status"], "summary_error")
            self.assertEqual(result["failure_code"], "unsafe_alignment_output")
            self.assertEqual(result["source_status"], "available")
            self.assertEqual(result["understanding_status"], "rejected")
            self.assertNotIn("claims", result)
            self.assertEqual(model.ask.call_count, 1)

    def test_bad_owner_video_reference_has_fixed_diagnostics_without_raw_input(self):
        model = MagicMock()
        result = read_owner_video(BINDING, self.home, model, {"bvid": "private-not-a-video"})
        self.assertEqual(result["failure_code"], "owner_video_resolve_failed")
        model.ask.assert_not_called()
        logs = "".join(p.read_text(encoding="utf-8") for p in (self.home / "logs").glob("*.jsonl"))
        self.assertNotIn("private-not-a-video", logs)


if __name__ == "__main__":
    unittest.main()
