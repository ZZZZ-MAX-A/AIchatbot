"""Video audio provenance and fallback regression; no model downloads or ASR comparison."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from src.bilibili_audio import (select_native_audio, augment_audio, validate_speech_evidence,
                                AudioReadError, read_audio)
from src.bilibili_browser_probe import capture_native_audio, RequestPolicy
from src.bilibili_connector import BilibiliConnectorError
from src.bilibili_diagnostics import DiagnosticLog

BV = "BV1xx411c7mD"
VIDEO = {"bvid": BV, "aid": 123, "pages": [{"cid": 345, "page": 1, "duration": 90}]}
IDENTITY = {"bvid": BV, "aid": 123, "cid": 345, "page": 1}
URL = "https://upos.example.bilivideo.com/audio?sign=private-test"
PLAYURL = "https://api.bilibili.com/x/player/wbi/playurl?bvid=" + BV + "&cid=345"


def payload():
    return {"code": 0, "data": {"dash": {"duration": 90, "audio": [
        {"baseUrl": "https://mcdn.bilivideo.cn:8082/audio", "backupUrl": [
            "https://untrusted.test/audio", URL], "bandwidth": 65000,
         "mimeType": "audio/mp4", "codecs": "mp4a.40.2"}]}}}


def evidence():
    return {"basis": "metadata_only", "segments": [], "characters": 0, "partial": True,
            "pages": [{**VIDEO["pages"][0], "status": "unavailable", "identity_verified": True,
                       "truncated": False, "last_caption_end": 0}],
            "video_identity": {"bvid": BV, "aid": 123}, "full_video_understanding": False}


class VideoAudioTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.log = DiagnosticLog(Path(self.folder.name))

    def test_selects_allowed_backup_without_relaxing_cdn_or_port_rules(self):
        selected = select_native_audio(payload(), VIDEO, request_identity=IDENTITY)
        self.assertEqual(selected["url"], URL)
        self.assertEqual(selected["identity"], IDENTITY)
        broken = payload()
        broken["data"]["dash"]["audio"][0]["backupUrl"] = ["https://untrusted.test/audio"]
        with self.assertRaises(BilibiliConnectorError):
            select_native_audio(broken, VIDEO, request_identity=IDENTITY)

    def test_rejects_wrong_part_duration_preview_and_identity(self):
        for data, identity in ((payload(), {**IDENTITY, "cid": 999}),
                               ({"code": 0, "data": {**payload()["data"], "is_preview": 1}}, IDENTITY),
                               ({"code": 0, "data": {"dash": {"duration": 999}}}, IDENTITY)):
            with self.subTest(data=data), self.assertRaises(BilibiliConnectorError):
                select_native_audio(data, VIDEO, request_identity=identity)

    def test_native_response_uses_network_id_and_validates_its_request(self):
        browser = MagicMock()
        browser.call.return_value = {"body": json.dumps(payload())}
        selected = capture_native_audio(browser, "s", VIDEO, {"network-id": PLAYURL},
            {"network-id": {"url": PLAYURL, "status": 200}}, {"network-id"})
        self.assertEqual(selected["url"], URL)
        browser.call.assert_called_once_with("Network.getResponseBody", {"requestId": "network-id"}, "s")

    def test_embedded_playinfo_used_when_page_makes_no_playurl_xhr(self):
        browser = MagicMock()
        browser.call.return_value = {"result": {"value": json.dumps(payload())}}
        selected = capture_native_audio(browser, "s", VIDEO, {}, {}, set())
        self.assertEqual(selected["identity"], IDENTITY)
        expression = browser.call.call_args.args[1]["expression"]
        for guard in ("Number(s.cid) !== e.cid", "Number(s.p) !== e.page", "v.bvid !== e.bvid"):
            self.assertIn(guard, expression)
        self.assertNotIn("fetch(", expression)
        browser.call.return_value = {"result": {"value": "null"}}
        self.assertIsNone(capture_native_audio(browser, "s", VIDEO, {}, {}, set()))

    def test_audio_only_policy_allows_playinfo_but_not_media_or_writes(self):
        policy = RequestPolicy(BV, allow_audio=True)
        self.assertTrue(policy.allow({"method": "GET", "url": PLAYURL}, "XHR"))
        self.assertFalse(policy.allow({"method": "GET", "url": URL}, "Media"))
        self.assertFalse(policy.allow({"method": "POST", "url": PLAYURL}, "XHR"))

    def test_complete_subtitles_skip_asr_and_errors_are_not_hidden(self):
        ev = evidence()
        ev["pages"][0].update(status="available", last_caption_end=90)
        with patch("src.bilibili_audio.read_audio") as read:
            augment_audio(ev, VIDEO, {345: {"identity": IDENTITY}}, diagnostics=self.log)
        read.assert_not_called()
        ev = evidence()
        ev["pages"][0]["status"] = "error"
        with patch("src.bilibili_audio.read_audio") as read:
            augment_audio(ev, VIDEO, {345: {"identity": IDENTITY}}, diagnostics=self.log)
        read.assert_not_called()

    def test_partial_speech_provenance_validates_and_cannot_claim_full_video(self):
        capture = {**IDENTITY, "identity_verified": True, "duration": 90, "source": "audio_asr",
                   "model": "SenseVoiceSmall INT8", "language": "auto", "start": 0., "end": 45.,
                   "partial": True, "truncated": False, "sha256": "a" * 64,
                   "timing_basis": "audio_windows_not_word_alignment"}
        capture.pop("page")
        capture["page"] = 1
        ev = evidence()
        with patch("src.bilibili_audio.read_audio", return_value={"status": "available", "capture": capture,
                "segments": [{"page": 1, "start": 0., "end": 25., "text": "synthetic speech", "source": "audio_asr"}]}):
            augment_audio(ev, VIDEO, {345: {"identity": IDENTITY}}, diagnostics=self.log)
        validate_speech_evidence(ev, bvid=BV)
        self.assertTrue(ev["partial"])
        self.assertEqual(ev["segments"][0]["id"], "A1")
        broken = deepcopy(ev)
        broken["audio_capture"][0]["cid"] = 999
        with self.assertRaises(ValueError):
            validate_speech_evidence(broken, bvid=BV)
        self.assertNotIn("synthetic speech", json.dumps(self.log.events))

    def test_failure_diagnostics_retain_only_fixed_stage(self):
        ev = evidence()
        with patch("src.bilibili_audio.read_audio", side_effect=AudioReadError("decode_failed")):
            augment_audio(ev, VIDEO, {345: {"identity": IDENTITY}}, diagnostics=self.log)
        self.assertEqual(self.log.events[-1]["audio_reason"], "decode_failed")
        self.assertFalse(ev["speech_transcribed"])
        self.assertNotIn("sign=", json.dumps(ev))


if __name__ == "__main__":
    unittest.main()
