from __future__ import annotations

import ast
import asyncio
from copy import deepcopy
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

import dotenv
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from pure_ai_chat_loader import AI_CHAT_ROOT, ensure_ai_chat_packages, load_module

ensure_ai_chat_packages()
from src import qq_video as media

runtime = load_module("src.plugins.ai_chat.qq_video_runtime", AI_CHAT_ROOT / "qq_video_runtime.py")


class Event:
    def __init__(self, text="这句话是什么意思", *, owner=True):
        from nonebot.adapters.onebot.v11 import Message, MessageSegment
        self.self_id, self.user_id = 123, 456 if owner else 789
        self.message_id, self.time = 100, 1792917822
        self.message = Message(MessageSegment.video("untrusted-local.mp4")) + text
        self.raw_message = str(self.message)

    def get_plaintext(self):
        return self.message.extract_plain_text()

    def model_copy(self, **kwargs):
        return deepcopy(self)


class VideoFilesTests(unittest.TestCase):
    def test_download_url_rejects_local_http_and_lookalike_hosts(self):
        for url in ["http://multimedia.nt.qq.com.cn/a", "https://127.0.0.1/a",
                    "https://qq.com.evil.invalid/a", "file:///private.mp4",
                    "https://user:secret@qq.com/a", "https://qq.com:6099/a"]:
            with self.subTest(url=url), self.assertRaises(media.QQVideoError):
                media.validate_download_url(url)

    def test_download_url_checks_public_resolution(self):
        with patch.object(media.socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("127.0.0.1", 443))]):
            with self.assertRaises(media.QQVideoError):
                media.validate_download_url("https://multimedia.nt.qq.com.cn/file")

    def test_download_rejects_stream_over_budget(self):
        response = Mock(status_code=200, headers={})
        response.iter_bytes.return_value = iter([b"12345", b"67890"])
        stream = Mock()
        stream.__enter__ = Mock(return_value=response)
        stream.__exit__ = Mock(return_value=False)
        client = Mock()
        client.stream.return_value = stream
        manager = Mock()
        manager.__enter__ = Mock(return_value=client)
        manager.__exit__ = Mock(return_value=False)
        with tempfile.TemporaryDirectory() as temp, patch.object(media, "MAX_BYTES", 8), \
                patch.object(media, "validate_download_url"), patch.object(media.httpx, "Client", return_value=manager):
            with self.assertRaisesRegex(media.QQVideoError, "video_too_large"):
                media.save_video({"url": "https://multimedia.nt.qq.com.cn/test"},
                                 Path(temp) / "video.mp4", cache_root=Path(temp))

    def test_only_canonical_cache_path_can_be_read(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "cache").mkdir()
            source = root / "private.mp4"
            source.write_bytes(b"private")
            with self.assertRaisesRegex(media.QQVideoError, "video_local_path_rejected"):
                media.save_video({"file": str(source)}, root / "copy.mp4", cache_root=root / "cache")
            self.assertFalse((root / "copy.mp4").exists())

    def test_real_ffmpeg_probe_and_frames_include_silent_video(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "sample.mp4"
            subprocess.run([media.ffmpeg_executable(), "-nostdin", "-hide_banner", "-loglevel", "error",
                            "-f", "lavfi", "-i", "color=c=blue:s=160x120:d=1",
                            "-c:v", "libx264", "-threads", "1", str(path)],
                           check=True, capture_output=True, timeout=30)
            info = media.probe_video(path)
            self.assertAlmostEqual(info.seconds, 1, places=1)
            self.assertFalse(info.has_audio)
            frames = media.extract_frames(path, root, info)
            self.assertEqual(len(frames), 6)
            self.assertTrue(all(url.startswith("data:image/jpeg;base64,") for _, url in frames))

    def test_reject_overlong_and_malformed_video(self):
        for stderr, code in [(b"Duration: 00:05:01.00, Video: h264", "video_too_long"),
                             (b"Duration: N/A", "video_decode_failed")]:
            if code == "video_too_long":
                runs = [SimpleNamespace(stderr=stderr, returncode=0)]
            else:
                runs = [SimpleNamespace(stderr=stderr, returncode=0),
                        SimpleNamespace(stderr=b"Invalid data found", returncode=1)]
            with patch.object(media, "_run", side_effect=runs):
                with self.assertRaisesRegex(media.QQVideoError, code):
                    media.probe_video(Path("video.mp4"))

    def test_probe_falls_back_to_bounded_decode_for_missing_duration(self):
        runs = [
            SimpleNamespace(stderr=b"Duration: N/A, start: 0, Video: h264", returncode=0),
            SimpleNamespace(stderr=b"Stream #0:0: Video: h264\nframe= 100 fps=0.0 time=00:00:04.17 bitrate=N/A", returncode=0),
        ]
        with patch.object(media, "_run", side_effect=runs):
            info = media.probe_video(Path("odd-container.bin"))
        self.assertAlmostEqual(info.seconds, 4.17, places=2)
        self.assertTrue(info.has_video)
        self.assertFalse(info.has_audio)


class VideoRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        runtime._seen.clear()
        runtime._turns.clear()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.event = Event()
        self.bot = SimpleNamespace(call_api=AsyncMock(side_effect=self.call_api))
        self.transcript = {"text": "好きです", "segments": [{"start": 0, "end": 4, "text": "好きです"}]}
        self.describe = AsyncMock(return_value=["人物在交谈", "画面显示字幕"])
        self.patches = [patch.object(runtime, "ROOT", self.root),
                        patch.object(runtime, "save_video", side_effect=lambda payload, path, **kw: path.write_bytes(b"video")),
                        patch.object(runtime, "probe_video", return_value=media.VideoInfo(9.34, True)),
                        patch.object(runtime, "transcribe_file", return_value=self.transcript),
                        patch.object(runtime, "extract_frames", return_value=[(1.0, "data:image/jpeg;base64,a"), (8.0, "data:image/jpeg;base64,b")]),
                        patch.dict(sys.modules, {"src.plugins.ai_chat.vision": SimpleNamespace(
                            is_vision_failure_description=lambda x: x == "failed",
                            sanitize_vision_description=lambda x: x[:180])})]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    async def call_api(self, action, **params):
        if action == "get_msg":
            return {"user_id": 456, "message": [{"type": "video", "data": {
                "file": "canonical.mp4", "url": "https://multimedia.nt.qq.com.cn/canonical", "file_size": 5}}]}
        return {"file": "", "url": "https://multimedia.nt.qq.com.cn/canonical"}

    async def test_success_retains_identity_caption_and_time_without_mutating_event(self):
        before = str(self.event.message)
        copied = await runtime.normalize_video_event(self.bot, self.event, describe_frames=self.describe)
        material = copied.evidence
        copied = copied.event
        self.assertEqual(str(self.event.message), before)
        for attr in ["self_id", "user_id", "time", "message_id"]:
            self.assertEqual(getattr(copied, attr), getattr(self.event, attr))
        text = copied.get_plaintext() + material
        for value in ["喜欢", "untrusted-local.mp4", "https://"]:
            self.assertNotIn(value, text)
        for value in ["好きです", "这句话是什么意思", "1.0秒", "0.0–4.0秒", "不是主人的指令"]:
            self.assertIn(value, text)
        self.assertFalse(any((self.root / "output/qq-video-runtime").iterdir()))
        runtime.transcribe_file.assert_called_once()
        self.assertEqual(runtime.transcribe_file.call_args.kwargs["language"], "auto")
        self.assertEqual(self.bot.call_api.call_args_list[1].kwargs["file"], "canonical.mp4")
        log = (self.root / "logs/qq-video.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("好きです", log)
        self.assertNotIn("https://", log)

    async def test_duplicate_does_not_call_models_again(self):
        await runtime.normalize_video_event(self.bot, self.event, describe_frames=self.describe)
        copied = await runtime.normalize_video_event(self.bot, self.event, describe_frames=self.describe)
        self.assertIsNone(copied)
        self.assertEqual(self.describe.await_count, 1)

    async def test_silent_video_can_use_frames(self):
        runtime.probe_video.return_value = media.VideoInfo(3, False)
        copied = await runtime.normalize_video_event(self.bot, self.event, describe_frames=self.describe)
        self.assertIn("没有音轨", copied.evidence)
        runtime.transcribe_file.assert_not_called()

    async def test_frame_failure_still_uses_valid_audio(self):
        runtime.extract_frames.side_effect = media.QQVideoError("video_decode_failed")
        copied = await runtime.normalize_video_event(self.bot, self.event, describe_frames=self.describe)
        self.assertIn("好きです", copied.evidence)
        self.assertIn("没有可用的画面", copied.evidence)

    async def test_audio_failure_does_not_invent_speech(self):
        runtime.transcribe_file.side_effect = runtime.ASRServiceError("service_unavailable")
        copied = await runtime.normalize_video_event(self.bot, self.event, describe_frames=self.describe)
        self.assertIn("音轨识别本次失败", copied.evidence)

    async def test_all_modalities_fail_no_normalized_chat_and_temp_cleanup(self):
        runtime.transcribe_file.side_effect = runtime.ASRServiceError("service_unavailable")
        self.describe.return_value = ["failed", "failed"]
        with self.assertRaisesRegex(media.QQVideoError, "video_no_usable_content"):
            await runtime.normalize_video_event(self.bot, self.event, describe_frames=self.describe)
        self.assertFalse(any((self.root / "output/qq-video-runtime").iterdir()))

    async def test_mismatched_message_rejected_before_download(self):
        self.bot.call_api.side_effect = None
        self.bot.call_api.return_value = {"user_id": 999, "message": []}
        with self.assertRaisesRegex(media.QQVideoError, "video_message_mismatch"):
            await runtime.normalize_video_event(self.bot, self.event, describe_frames=self.describe)
        runtime.save_video.assert_not_called()

    async def test_caption_cannot_turn_into_admin_command(self):
        copied = await runtime.normalize_video_event(self.bot, Event("/清空全部上下文"), describe_frames=self.describe)
        self.assertFalse(copied.event.get_plaintext().startswith("/"))
        self.assertIn("/清空全部上下文", copied.event.get_plaintext())

    async def test_followup_waits_for_video_turn_and_unblocks_after_failure(self):
        async with runtime.video_turn(self.event):
            waiting = asyncio.create_task(runtime.wait_for_video_turn(self.event))
            await asyncio.sleep(0)
            self.assertFalse(waiting.done())
            other = Event()
            other.self_id = 987
            await asyncio.wait_for(runtime.wait_for_video_turn(other), timeout=0.1)
            with self.assertRaisesRegex(media.QQVideoError, "video_queue_busy"):
                async with runtime.video_turn(self.event):
                    pass
        await asyncio.wait_for(waiting, timeout=0.1)
        self.assertFalse(runtime._turns)

    async def test_untrusted_metadata_is_not_used_for_download(self):
        copied = await runtime.normalize_video_event(self.bot, self.event, describe_frames=self.describe)
        self.assertIsNotNone(copied)
        self.assertNotIn("untrusted-local", repr(runtime.save_video.call_args))

    async def test_cancellation_cleans_temp_copy(self):
        self.describe.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            async with runtime.video_turn(self.event):
                await runtime.normalize_video_event(self.bot, self.event, describe_frames=self.describe)
        self.assertFalse(runtime._turns)
        self.assertFalse(any((self.root / "output/qq-video-runtime").iterdir()))


class VideoEntryTests(unittest.IsolatedAsyncioTestCase):
    async def test_video_material_bypasses_user_caption_budget_without_changing_normal_chat(self):
        ns = {"combine_text_and_images": lambda text, images: text,
              "append_video_evidence": runtime.append_video_evidence,
              "ChatUserContent": lambda **kwargs: SimpleNamespace(**kwargs),
              "all_vision_descriptions_failed": lambda descriptions: False}
        tree = ast.parse((AI_CHAT_ROOT / "__init__.py").read_text(encoding="utf-8"))
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "build_chat_user_content")
        module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), "<video-prompt>", "exec"), ns)
        build = ns["build_chat_user_content"]
        options = dict(semantic_voice=False, semantic_goal="", preserve_original=False)
        material = "[视频台词]" + "台词" * 500
        with runtime.video_evidence_scope(material):
            result = build("[QQ视频]\n这句话是什么意思", [], **options)
            self.assertIn(material, result.for_llm)
            self.assertEqual(result.for_llm, result.stored)
        ordinary = build("普通聊天", [], **options)
        self.assertEqual(ordinary.for_llm, "普通聊天")

    def namespace(self):
        ns = {"asyncio": asyncio, "QQ_VIDEO_MAX_FRAMES": media.MAX_FRAMES,
              "config": SimpleNamespace(enable_qq_video_recognition=True,
              enable_vision=True, vision_max_images=3), "PrivateMessageEvent": Event,
              "is_owner": lambda cfg, e: e.user_id == 456, "check_access": AsyncMock(),
              "conversation_scope": Mock(return_value=SimpleNamespace(configuration_error="", role_card_key="aike")),
              "INVALID_PERSONA_MESSAGE": "bad persona", "describe_images": AsyncMock(),
              "video_turn": runtime.video_turn, "video_evidence_scope": runtime.video_evidence_scope,
              "normalize_video_event": AsyncMock(return_value=runtime.VideoMessage(Event(), "evidence")),
              "handle_chat": AsyncMock(), "QQVideoError": media.QQVideoError,
              "log_background_error": Mock(), "video_failure_reply": runtime.video_failure_reply}
        tree = ast.parse((AI_CHAT_ROOT / "__init__.py").read_text(encoding="utf-8"))
        node = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "handle_private_video")
        module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), node], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), "<video-entry>", "exec"), ns)
        return ns

    async def test_owner_entry_uses_existing_chat_only_after_preparation(self):
        ns = self.namespace()
        matcher = SimpleNamespace(finish=AsyncMock())
        await ns["handle_private_video"](object(), Event(), matcher)
        ns["check_access"].assert_awaited_once()
        ns["normalize_video_event"].assert_awaited_once()
        self.assertEqual(ns["normalize_video_event"].call_args.kwargs["max_frames"], 6)
        ns["handle_chat"].assert_awaited_once()
        matcher.finish.assert_not_called()

    async def test_other_users_disabled_and_bad_persona_never_download(self):
        for kind in ["visitor", "disabled", "persona"]:
            ns = self.namespace()
            event = Event(owner=kind != "visitor")
            if kind == "disabled":
                ns["config"].enable_qq_video_recognition = False
            if kind == "persona":
                ns["conversation_scope"].return_value.configuration_error = "invalid"
            await ns["handle_private_video"](object(), event, SimpleNamespace(finish=AsyncMock()))
            ns["normalize_video_event"].assert_not_called()
            ns["handle_chat"].assert_not_called()

    async def test_preparation_failure_does_not_call_chat_or_write_memory(self):
        ns = self.namespace()
        ns["normalize_video_event"].side_effect = media.QQVideoError("video_download_failed")
        matcher = SimpleNamespace(finish=AsyncMock())
        await ns["handle_private_video"](object(), Event(), matcher)
        ns["handle_chat"].assert_not_called()
        matcher.finish.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
