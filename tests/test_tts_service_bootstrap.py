from __future__ import annotations

import ast
import asyncio
import io
import json
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import httpx
from pure_ai_chat_loader import AI_CHAT_ROOT, ensure_ai_chat_packages, load_module


class TtsServiceBootstrapTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        ensure_ai_chat_packages()
        cls.service = load_module("src.plugins.ai_chat.tts_service_bootstrap_test", AI_CHAT_ROOT / "tts_service.py")
        cls.backend = load_module("src.cloud_tts", AI_CHAT_ROOT.parents[1] / "cloud_tts.py")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.env = {
            "ALIYUN_BAILIAN_BASE_URL": "https://workspace.cn-beijing.maas.aliyuncs.com/compatible-mode/v1",
            "ALIYUN_BAILIAN_API_KEY": "secret-test-key",
            "TTS_VOICE": "qwen-audio-3.1-tts-flash-aike-test",
            "TTS_MODEL": "qwen-audio-3.1-tts-flash",
            "LINYIN_TTS_VOICE": "cosyvoice-v3.5-flash-linyin-test",
            "LINYIN_TTS_MODEL": "cosyvoice-v3.5-flash",
        }
        self.engine = self.backend.CloudTts(self.env, self.root)
        self.log_patch = patch.object(self.service, 'PROJECT_ROOT', self.root)
        self.log_patch.start()
        self.addCleanup(self.log_patch.stop)

    @staticmethod
    def wav(seconds=0.1, rate=24000):
        stream = io.BytesIO()
        with wave.open(stream, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(b"\x01\x00" * int(rate * seconds))
        raw = bytearray(stream.getvalue())
        struct.pack_into("<I", raw, 4, 0x7fffffff)
        struct.pack_into("<I", raw, 40, 0x7fffffff)
        return bytes(raw)

    def mock_client(self, handler):
        factory = httpx.AsyncClient
        return patch.object(self.backend.httpx, "AsyncClient", side_effect=lambda **kwargs: factory(transport=httpx.MockTransport(handler), **kwargs))

    def test_no_local_model_imports(self):
        for p in (AI_CHAT_ROOT / "tts_service.py", AI_CHAT_ROOT.parents[1] / "cloud_tts.py"):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            modules = [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
            modules += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
            self.assertFalse(any(m and m.split(".")[0] in {"torch", "indextts"} for m in modules))

    async def test_health_is_free_and_does_not_load_runtime(self):
        with patch.object(self.service, "engine", self.engine), patch.object(self.engine, "synthesize", side_effect=AssertionError("paid call")):
            result = await self.service.health()
        self.assertTrue(result["ok"])
        self.assertFalse(result["loaded"])
        self.assertFalse(result["runtime_imported"])
        self.assertIsNone(result["gpu_memory_mb"])
        self.assertEqual(result["provider"], "aliyun_bailian")
        self.assertNotIn("secret-test-key", json.dumps(result))

    def test_language_boundaries_keep_kanji_and_particles(self):
        self.assertEqual(self.backend.language_units('字幕是「だが断る」，就是拒绝喔。'),
                         [('字幕是', 'zh'), ('だが断る', 'ja'), ('，就是拒绝喔。', 'zh')])
        self.assertEqual(self.backend.language_units('后来一句「何？」是“什么”的意思。', japanese_context=True),
                         [('后来一句', 'zh'), ('何？', 'ja'), ('是“什么”的意思。', 'zh')])
        self.assertEqual(self.backend.language_units('爱可还在，狗修金别担心喔。'), [('爱可还在，狗修金别担心喔。', 'zh')])

    async def test_roles_models_rates_and_valid_wav_without_extra_gaps(self):
        calls = []
        def handler(req):
            if req.method == "POST":
                body = json.loads(req.content)
                calls.append(body)
                self.assertEqual(req.url.path, "/api/v1/services/audio/tts/SpeechSynthesizer")
                return httpx.Response(200, json={"output": {"audio": {"url": "http://result.oss-cn-beijing.aliyuncs.com/a.wav"}}, "usage": {"characters": 3, "private": "omit"}})
            self.assertNotIn("authorization", req.headers)
            return httpx.Response(200, content=self.wav())
        with self.mock_client(handler):
            aike = await self.engine.synthesize(['爱可记得「だが断る」，会陪着您喔。'], self.env['TTS_VOICE'], 'a'*32, 20)
            linyin = await self.engine.synthesize(['我在。'], self.env['LINYIN_TTS_VOICE'], 'b'*32, 20)
        self.assertEqual([c['input']['language_hints'] for c in calls], [['zh'], ['ja'], ['zh'], ['zh']])
        self.assertEqual([c['input']['rate'] for c in calls], [1.0, 0.8, 1.0, 1.0])
        self.assertEqual([c['input']['seed'] for c in calls], [42, 42, 42, 0])
        self.assertEqual([s['seed'] for s in aike['segments']], [42, 42, 42])
        self.assertEqual(linyin['segments'][0]['seed'], 0)
        self.assertEqual(calls[-1]['model'], 'cosyvoice-v3.5-flash')
        self.assertEqual(calls[0]['model'], 'qwen-audio-3.1-tts-flash')
        self.assertEqual(calls[1]['input']['text'], 'だが断る')
        with wave.open(aike['audio_path'], 'rb') as r:
            self.assertEqual(r.getnframes(), 7200)
        self.assertAlmostEqual(aike['duration_seconds'], 0.3)
        self.assertEqual(linyin['segments'][0]['usage'], {'characters': 3})

    def test_aike_seed_tuning_is_scoped_to_selected_flash_model(self):
        engine = self.backend.CloudTts(
            {**self.env, 'TTS_MODEL': 'qwen-audio-3.1-tts-plus'}, self.root)
        self.assertEqual(engine.routes[self.env['TTS_VOICE']].seed, 0)

    async def test_unknown_voice_or_invalid_id_has_no_paid_request(self):
        with patch.object(self.backend.httpx, 'AsyncClient', side_effect=AssertionError('must not call cloud')):
            for voice, artifact in [('unknown', ''), (self.env['TTS_VOICE'], '../bad')]:
                with self.assertRaises(self.backend.TtsError):
                    await self.engine.synthesize(['test'], voice, artifact, 20)

    async def test_failure_cleans_partial_artifacts_and_does_not_retry(self):
        posts = []
        def handler(req):
            if req.method == 'POST':
                posts.append(1)
                if len(posts) == 2:
                    return httpx.Response(500, text='private provider failure')
                return httpx.Response(200, json={'output': {'audio': {'url': 'https://result.aliyuncs.com/a.wav'}}})
            return httpx.Response(200, content=self.wav())
        with self.mock_client(handler), self.assertRaises(httpx.HTTPStatusError):
            await self.engine.synthesize(['one', 'two'], self.env['TTS_VOICE'], 'c'*32, 20)
        self.assertEqual(len(posts), 2)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_invalid_audio_or_duration_failure_cleans_files(self):
        for raw, limit in [(b'invalid audio', 20), (self.wav(2), 1), (self.wav(rate=16000), 20)]:
            def handler(req):
                if req.method == 'POST':
                    return httpx.Response(200, json={'output': {'audio': {'url': 'https://result.aliyuncs.com/a.wav'}}})
                return httpx.Response(200, content=raw)
            with self.mock_client(handler), self.assertRaises(self.backend.TtsError):
                await self.engine.synthesize(['hello'], self.env['TTS_VOICE'], '', limit)
            self.assertEqual(list(self.root.iterdir()), [])

    async def test_service_errors_are_redacted(self):
        with patch.object(self.service.engine, 'synthesize', side_effect=RuntimeError('secret-key signed-url private-text')):
            result = await self.service.tts(self.service.TtsRequest(segments=['private-text']))
        self.assertEqual(result['error'], 'tts_failed')
        self.assertNotIn('secret-key', json.dumps(result))
        self.assertNotIn('private-text', json.dumps(result))

    async def test_provider_http_failures_use_safe_actionable_codes(self):
        for status, expected in [(401, 'authorization_failed'), (404, 'model_not_found'),
                                 (429, 'provider_rate_limited'), (500, 'provider_synthesis_failed')]:
            with patch.object(self.service.engine, 'synthesize', side_effect=httpx.HTTPStatusError(
                    'private response', request=httpx.Request('POST', 'https://provider.invalid'),
                    response=httpx.Response(status))):
                result = await self.service.tts(self.service.TtsRequest(segments=['private-text']))
            self.assertEqual(result['error'], expected)
            self.assertNotIn('private-text', json.dumps(result))
        log = (self.root / 'logs/cloud-tts.jsonl').read_text(encoding='utf-8')
        self.assertNotIn('private-text', log)
        self.assertNotIn('provider.invalid', log)
        self.assertIn('"http_status": 500', log)

    def test_download_url_is_provider_bounded(self):
        for url in ['http://127.0.0.1/private', 'https://example.org/a', 'https://result.aliyuncs.com@evil.org/a']:
            with self.assertRaises(self.backend.TtsError):
                self.engine._download_url({'output': {'audio': {'url': url}}})


if __name__ == '__main__':
    unittest.main()
