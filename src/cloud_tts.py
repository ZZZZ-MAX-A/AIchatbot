"""Provider client and bounded WAV artifact handling for production TTS."""
from __future__ import annotations

import re
import asyncio
import struct
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Any
from urllib.parse import urlsplit, urlunsplit

import httpx


class TtsError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class VoiceRoute:
    model: str
    persona: str
    seed: int = 0


def repair_wav_header(raw: bytes) -> bytes:
    if len(raw) < 44 or raw[:4] != b"RIFF" or raw[8:12] != b"WAVE":
        raise TtsError("provider_audio_invalid")
    data_offset = 12
    while data_offset + 8 <= len(raw) and raw[data_offset:data_offset+4] != b"data":
        size = struct.unpack_from("<I", raw, data_offset + 4)[0]
        data_offset += 8 + size + (size % 2)
    if data_offset + 8 > len(raw):
        raise TtsError("provider_audio_invalid")
    payload = raw[data_offset + 8:]
    header = bytearray(raw[:data_offset + 8])
    struct.pack_into("<I", header, 4, len(raw) - 8)
    struct.pack_into("<I", header, data_offset + 4, len(payload))
    return bytes(header) + payload


def language_units(text: str, *, japanese_context: bool = False) -> list[tuple[str, str]]:
    """Keep Chinese semantic units, isolate Japanese quotations including kanji.

    Han-only quotations are ambiguous; only short Japanese interjections or
    Japanese brackets with an established Japanese context use the ja route.
    """
    quote = re.compile(r'「([^」]*)」|『([^』]*)』|“([^”]*)”|"([^"\n]*)"')
    kana = re.compile(r"[\u3040-\u30ff]")
    selected: list[tuple[int, int, str]] = []
    for match in quote.finditer(text):
        content = next(g for g in match.groups() if g is not None)
        japanese = bool(kana.search(content)) or bool(re.fullmatch(r"(?:何|はい|え|そう)[？！!?…。]*", content))
        if not japanese and japanese_context and match.group(0).startswith(("「", "『")):
            japanese = bool(re.fullmatch(r"[\u3400-\u9fff？！!?…。]{1,12}", content))
        if japanese:
            selected.append((match.start(), match.end(), content))
    # For unquoted Japanese use kana-bearing word runs.  Explicit quotes give
    # the most reliable language boundary when Chinese and Japanese share Han.
    for match in re.finditer(r"[\u3400-\u9fff\u3040-\u30ffー]+", text):
        if kana.search(match.group()) and not any(a <= match.start() < b for a,b,_ in selected):
            selected.append((match.start(), match.end(), match.group()))
    units: list[tuple[str, str]] = []
    cursor = 0
    for start, end, content in sorted(selected):
        if start < cursor:
            continue
        chinese = text[cursor:start].strip()
        if chinese and re.search(r"\w", chinese):
            units.append((chinese, "zh"))
        if content.strip():
            units.append((content.strip(), "ja"))
        cursor = end
    rest = text[cursor:].strip()
    if rest and re.search(r"\w", rest):
        units.append((rest, "zh"))
    return units


class CloudTts:
    def __init__(self, env: Mapping[str, str], temp_dir: Path):
        self.env = env
        self.temp_dir = temp_dir
        self.base_url = env.get("ALIYUN_BAILIAN_BASE_URL", "").strip()
        self.api_key = env.get("ALIYUN_BAILIAN_API_KEY", "").strip()
        self.routes: dict[str, VoiceRoute] = {}
        if env.get("TTS_VOICE", "").strip():
            model = env.get("TTS_MODEL", "qwen-audio-3.1-tts-flash")
            # Seed 42 improved the reported artifact in the controlled Aike audition.
            self.routes[env["TTS_VOICE"].strip()] = VoiceRoute(
                model, "aike", seed=42 if model == "qwen-audio-3.1-tts-flash" else 0)
        if env.get("LINYIN_TTS_VOICE", "").strip():
            self.routes[env["LINYIN_TTS_VOICE"].strip()] = VoiceRoute(env.get("LINYIN_TTS_MODEL", "cosyvoice-v3.5-flash"), "linyin")

    @property
    def ready(self) -> bool:
        p = urlsplit(self.base_url)
        return bool(self.api_key and p.scheme in {"http", "https"} and p.netloc and self.routes)

    def endpoint(self) -> str:
        p = urlsplit(self.base_url)
        if p.scheme not in {"http", "https"} or not p.netloc:
            raise TtsError("provider_not_configured")
        return urlunsplit((p.scheme, p.netloc, "/api/v1/services/audio/tts/SpeechSynthesizer", "", ""))

    @staticmethod
    def _download_url(payload: Any) -> str:
        try:
            url = str(payload["output"]["audio"]["url"])
        except (KeyError, TypeError):
            raise TtsError("provider_audio_missing")
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        if (p.scheme not in {"http", "https"} or not host.endswith(".aliyuncs.com")
                or p.username or p.password or p.fragment or p.port not in {None, 443}):
            raise TtsError("provider_audio_url_invalid")
        return url

    async def _one(self, client: httpx.AsyncClient, text: str, voice: str, route: VoiceRoute, lang: str) -> tuple[bytes, dict]:
        if len(text) > 260:
            raise TtsError("text_too_long")
        body = {"model": route.model, "input": {"text": text, "voice": voice, "format": "wav", "sample_rate": 24000, "rate": 0.8 if lang == "ja" else 1.0, "seed": route.seed, "language_hints": [lang]}}
        response = await client.post(self.endpoint(), headers={"Authorization": f"Bearer {self.api_key}"}, json=body)
        response.raise_for_status()
        payload = response.json()
        chunks: list[bytes] = []
        size = 0
        async with client.stream("GET", self._download_url(payload), follow_redirects=False) as audio:
            audio.raise_for_status()
            async for chunk in audio.aiter_bytes():
                size += len(chunk)
                if size > 12 * 1024 * 1024:
                    raise TtsError("provider_audio_too_large")
                chunks.append(chunk)
        usage = payload.get("usage", {})
        safe_usage = {k: v for k,v in usage.items() if k in {"input_tokens", "output_tokens", "characters", "total_tokens"} and isinstance(v, (int, float))} if isinstance(usage, dict) else {}
        return repair_wav_header(b"".join(chunks)), safe_usage

    async def synthesize(self, segments: list[str], voice_id: str, artifact_id: str, max_seconds: int) -> dict:
        segments = [s.strip() for s in segments if s and s.strip()]
        if not self.ready:
            raise TtsError("provider_not_configured")
        if not segments or len(segments) > 24 or sum(map(len, segments)) > 2000:
            raise TtsError("segments_invalid")
        if any(len(s) > 260 for s in segments) or not 1 <= max_seconds <= 120:
            raise TtsError("request_limit_invalid")
        jp_context = bool(re.search(r"[\u3040-\u30ff]", "".join(segments)))
        units = [unit for text in segments for unit in language_units(text, japanese_context=jp_context)]
        if not units or len(units) > 48:
            raise TtsError("segments_invalid")
        route = self.routes.get(voice_id.strip())
        if route is None:
            raise TtsError("voice_not_configured")
        if artifact_id and not re.fullmatch(r"[0-9a-f]{32}", artifact_id):
            raise TtsError("artifact_id_invalid")
        run_id = artifact_id or uuid.uuid4().hex
        directory = self.temp_dir / f"tts_{run_id}_segments"
        output = self.temp_dir / f"tts_{run_id}.wav"
        # Do not overwrite an existing caller-selected artifact.
        if output.exists():
            raise TtsError("artifact_exists")
        directory.mkdir(parents=True, exist_ok=False)
        try:
            async with asyncio.timeout(230), httpx.AsyncClient(timeout=httpx.Timeout(90, connect=10), follow_redirects=False) as client:
                details: list[dict] = []
                chunks: list[bytes] = []
                cumulative_seconds = 0.0
                for i, (text, lang) in enumerate(units, 1):
                    chunk, usage = await self._one(client, text, voice_id.strip(), route, lang)
                    part = directory / f"segment_{i:02d}.wav"
                    part.write_bytes(chunk)
                    chunks.append(chunk)
                    with wave.open(str(part), "rb") as r:
                        if r.getnchannels() != 1 or r.getsampwidth() != 2 or r.getframerate() != 24000 or r.getcomptype() != "NONE":
                            raise TtsError("provider_audio_format_invalid")
                        seconds = r.getnframes() / r.getframerate()
                        if seconds <= 0:
                            raise TtsError("provider_audio_invalid")
                        cumulative_seconds += seconds
                        if cumulative_seconds > max_seconds:
                            raise TtsError("audio_too_long")
                        details.append({"index": i, "text": text, "seconds": round(seconds, 3), "bytes": len(chunk), "model": route.model, "language": lang, "seed": route.seed, "usage": usage})
            with wave.open(str(directory / "segment_01.wav"), "rb") as first:
                params = first.getparams()
            frames = 0
            with wave.open(str(output), "wb") as writer:
                writer.setparams(params)
                for i in range(len(details)):
                    with wave.open(str(directory / f"segment_{i+1:02d}.wav"), "rb") as reader:
                        data = reader.readframes(reader.getnframes())
                    writer.writeframes(data)
                    frames += len(data) // (params.nchannels * params.sampwidth)
            duration = frames / params.framerate
            if max_seconds > 0 and duration > max_seconds:
                raise TtsError("audio_too_long")
            return {"ok": True, "audio_path": str(output), "language": "zh", "duration_seconds": round(duration, 3), "segments": details, "pauses_ms": [], "cache_hit": False}
        except BaseException:
            output.unlink(missing_ok=True)
            for child in directory.glob("*"):
                child.unlink(missing_ok=True)
            directory.rmdir()
            raise
