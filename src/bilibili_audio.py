"""Bounded native-page audio -> local ASR; no signed URL enters reports."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

import httpx

from .bilibili_connector import BilibiliConnectorError, BilibiliClient
from .local_asr_service import ASRServiceError, ROOT, transcribe_file

MAX_AUDIO_SECONDS = 600
MAX_AUDIO_BYTES = 32 * 1024 * 1024
MAX_AUDIO_CHARACTERS = 6000


class AudioReadError(BilibiliConnectorError):
    def __init__(self, reason):
        super().__init__("视频音轨处理未完成")
        self.reason = reason


def safe_audio_url(value):
    if not isinstance(value, str) or len(value) > 8192:
        raise BilibiliConnectorError("音轨地址无效")
    parts = urlsplit(value)
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443)
            or not host.endswith((".bilivideo.com", ".bilivideo.cn")) or parts.fragment):
        raise BilibiliConnectorError("音轨地址不在允许的 HTTPS CDN 范围")
    return value


def select_native_audio(payload, video, *, request_identity=None):
    """Accept DASH AAC from one page-native playurl with bound aid/cid/page."""
    page = video["pages"][0]
    expected = {"bvid": video["bvid"], "aid": video["aid"], "cid": page["cid"], "page": page["page"]}
    if request_identity != expected:
        raise BilibiliConnectorError("音轨播放请求与视频分 P 身份不一致")
    if not isinstance(payload, dict) or payload.get("code") != 0:
        raise BilibiliConnectorError("音轨播放信息不可用")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("is_preview") or data.get("isPreview"):
        raise BilibiliConnectorError("音轨播放信息不可用")
    for key, value in (("aid", video["aid"]), ("cid", page["cid"]), ("bvid", video["bvid"])):
        if key in data and str(data[key]) != str(value):
            raise BilibiliConnectorError("音轨播放信息身份不符")
    dash = data.get("dash")
    if not isinstance(dash, dict):
        raise BilibiliConnectorError("未取得独立 DASH 音轨")
    duration = float(dash.get("duration", 0))
    if not math.isfinite(duration) or abs(duration - page["duration"]) > max(3, page["duration"] * .02):
        raise BilibiliConnectorError("音轨时长与视频分 P 不一致")
    tracks = dash.get("audio", [])
    if not isinstance(tracks, list):
        raise BilibiliConnectorError("音轨列表无效")
    choices = []
    for track in tracks:
        if not isinstance(track, dict):
            continue
        if track.get("mimeType", track.get("mime_type")) != "audio/mp4":
            continue
        if not str(track.get("codecs", "")).startswith("mp4a"):
            continue
        rate = track.get("bandwidth")
        if type(rate) is not int or not 0 < rate <= 1000000:
            continue
        backups = track.get("backupUrl", track.get("backup_url", []))
        urls = [track.get("baseUrl") or track.get("base_url")]
        if isinstance(backups, list):
            urls.extend(backups[:8])
        for candidate in urls:
            try:
                url = safe_audio_url(candidate)
            except (BilibiliConnectorError, ValueError):
                continue
            choices.append((rate, url))
            break
    if not choices:
        raise BilibiliConnectorError("没有预算内的 AAC 音轨")
    rate, url = min(choices)
    return {"url": url, "bandwidth": rate, "identity": expected, "duration": duration}


def download_audio(source, path: Path, *, client=None):
    url = safe_audio_url(source["url"])
    started = time.monotonic()
    owned = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(15, connect=8), follow_redirects=False, trust_env=False)
    try:
        with client.stream("GET", url, headers={"User-Agent": BilibiliClient.USER_AGENT,
                           "Referer": "https://www.bilibili.com/", "Accept-Encoding": "identity"}) as response:
            if response.status_code != 200:
                raise BilibiliConnectorError("音轨 CDN 未返回完整文件")
            length = response.headers.get("content-length")
            if length and (not length.isdigit() or int(length) > MAX_AUDIO_BYTES):
                raise BilibiliConnectorError("音轨文件超过下载预算")
            total = 0
            with path.open("xb") as output:
                for chunk in response.iter_bytes(256 * 1024):
                    total += len(chunk)
                    if total > MAX_AUDIO_BYTES or time.monotonic() - started > 45:
                        raise BilibiliConnectorError("音轨下载超出预算")
                    output.write(chunk)
            if not total:
                raise BilibiliConnectorError("音轨文件为空")
    except httpx.HTTPError:
        raise BilibiliConnectorError("音轨 CDN 读取失败") from None
    finally:
        if owned:
            client.close()


def normalize_audio(source: Path, target: Path, seconds: int):
    """Crop only local bytes; signed URLs never enter FFmpeg argv or stderr."""
    python = ROOT / "tools/asr/.venv/Scripts/python.exe"
    try:
        lookup = subprocess.run([str(python), "-B", "-c",
                                 "import imageio_ffmpeg;print(imageio_ffmpeg.get_ffmpeg_exe())"],
                                capture_output=True, timeout=15,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ffmpeg = lookup.stdout.decode("utf-8").strip()
        if lookup.returncode or not Path(ffmpeg).is_file():
            raise ValueError()
        run = subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
                              "-protocol_whitelist", "file,pipe", "-threads", "1", "-i", str(source),
                              "-map", "0:a:0", "-vn", "-t", str(seconds), "-ac", "1", "-ar", "16000",
                              "-threads", "1", "-c:a", "pcm_s16le", "-f", "wav", str(target)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if run.returncode or not target.is_file() or target.stat().st_size < 44:
            raise ValueError()
    except (OSError, ValueError, subprocess.SubprocessError):
        raise BilibiliConnectorError("本地音轨解码失败") from None


def read_audio(source, page, *, seconds=MAX_AUDIO_SECONDS, char_budget=MAX_AUDIO_CHARACTERS):
    if source.get("identity", {}).get("cid") != page["cid"] or source["identity"].get("page") != page["page"]:
        raise BilibiliConnectorError("音轨来源身份不符")
    seconds = min(seconds, MAX_AUDIO_SECONDS, int(math.ceil(page["duration"])))
    with tempfile.TemporaryDirectory(prefix="aike-bili-audio-") as folder:
        raw, wav = Path(folder)/"source.m4s", Path(folder)/"audio.wav"
        try:
            download_audio(source, raw)
        except (BilibiliConnectorError, OSError):
            raise AudioReadError("download_failed") from None
        try:
            normalize_audio(raw, wav, seconds)
        except (BilibiliConnectorError, OSError):
            raise AudioReadError("decode_failed") from None
        digest = hashlib.sha256(wav.read_bytes()).hexdigest()
        try:
            transcript = transcribe_file(wav, language="auto", max_seconds=seconds, source="bilibili")
        except (ASRServiceError, OSError):
            raise AudioReadError("transcription_failed") from None
    duration = transcript.get("audio_seconds")
    if (type(duration) not in (float, int) or not math.isfinite(duration)
            or not 0 < duration <= seconds + .05
            or duration < min(page["duration"], seconds) - 3):
        raise BilibiliConnectorError("音轨实际范围不足以对应视频时长")
    segments, used, truncated, previous = [], 0, False, -1.0
    for segment in transcript.get("segments", []):
        start, end, text = segment.get("start"), segment.get("end"), segment.get("text")
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(end)
                or not previous <= start <= end <= duration + .05
                or not isinstance(text, str) or not text.strip()):
            raise BilibiliConnectorError("转写时间范围或正文无效")
        previous = start
        if used + len(text) > char_budget:
            truncated = True
            break
        segments.append({"page": page["page"], "start": start, "end": end, "text": text, "source": "audio_asr"})
        used += len(text)
    return {"status": "available" if segments else "no_speech_detected", "segments": segments,
            "capture": {"page": page["page"], "cid": page["cid"], "bvid": source["identity"]["bvid"],
                        "aid": source["identity"]["aid"], "identity_verified": True,
                        "source": "audio_asr", "model": "SenseVoiceSmall INT8", "language": "auto",
                        "start": 0.0, "end": round(duration, 3), "duration": page["duration"],
                        "partial": duration + .1 < page["duration"] or truncated,
                        "truncated": truncated, "sha256": digest, "timing_basis": "audio_windows_not_word_alignment"}}


def augment_audio(evidence, video, sources, *, diagnostics):
    """Keep subtitles when present; add bounded speech evidence for absent tracks."""
    evidence["audio_capture"] = []
    remaining = MAX_AUDIO_SECONDS
    chars = min(MAX_AUDIO_CHARACTERS, max(0, 12000 - evidence.get("characters", 0)))
    for info in evidence["pages"]:
        # Do not hide an identity/HTTP/subtitle parsing failure with another route.
        if info["status"] == "error" or not info.get("identity_verified"):
            continue
        sufficient = info["status"] == "available" and not info.get("truncated") and info.get("last_caption_end", 0) >= info["duration"] * .85
        if sufficient:
            continue
        page = next((p for p in video["pages"] if p["cid"] == info["cid"]), None)
        source = sources.get(info["cid"])
        if not page or not source or remaining <= 0 or chars <= 0:
            evidence["audio_capture"].append({"page": info["page"], "status": "unavailable"})
            continue
        try:
            result = read_audio(source, page, seconds=remaining, char_budget=chars)
        except BilibiliConnectorError as exc:
            evidence["audio_capture"].append({"page": info["page"], "status": "unavailable"})
            diagnostics.record("check", "evidence", check="audio_capture", ok=False,
                               audio_reason=exc.reason if isinstance(exc, AudioReadError) else "validation_failed")
            continue
        capture = {**result["capture"], "status": result["status"]}
        evidence["audio_capture"].append(capture)
        remaining -= int(math.ceil(capture["end"]))
        diagnostics.record("check", "evidence", check="audio_capture", ok=bool(result["segments"]),
                           audio_reason="transcribed" if result["segments"] else "no_speech",
                           audio_seconds=capture["end"], segments=len(result["segments"]))
        if not result["segments"]:
            continue
        for segment in result["segments"]:
            segment["id"] = f"A{1 + sum(s.get('source') == 'audio_asr' for s in evidence['segments'])}"
            evidence["segments"].append(segment)
            chars -= len(segment["text"])
        info["status"] = "available"
    evidence["characters"] = sum(len(s["text"]) for s in evidence["segments"])
    evidence["speech_transcribed"] = any(s.get("source") == "audio_asr" for s in evidence["segments"])
    # No waveform is supplied to the chat model. ASR text only covers speech.
    evidence["audio_reviewed"] = False
    if evidence["speech_transcribed"]:
        evidence["partial"] = (len(evidence["pages"]) != len(video["pages"])
            or any(p["status"] != "available" or p.get("truncated") for p in evidence["pages"])
            or any(c.get("partial", False) for c in evidence["audio_capture"]))
        evidence["basis"] = "speech_and_frames" if evidence.get("frames") else "speech"
        evidence["provenance_version"] = 4
    return evidence


def validate_speech_evidence(evidence, *, bvid=None):
    """Bind ASR excerpts to bounded, fingerprinted audio ranges and video IDs."""
    segments = [s for s in evidence["segments"] if s.get("source") == "audio_asr"]
    if not segments:
        if evidence.get("speech_transcribed") or evidence["basis"] in {"speech", "speech_and_frames"}:
            raise ValueError()
        return
    if evidence.get("speech_transcribed") is not True or evidence.get("audio_reviewed") is not False:
        raise ValueError()
    if evidence.get("full_video_understanding") is not False or evidence.get("provenance_version") != 4:
        raise ValueError()
    identity = evidence["video_identity"]
    pages = {p["page"]: p for p in evidence["pages"]}
    captures = [c for c in evidence.get("audio_capture", []) if c.get("status") == "available"]
    by_page = {c["page"]: c for c in captures}
    if len(by_page) != len(captures) or not captures:
        raise ValueError()
    total = 0
    for capture in captures:
        page = pages[capture["page"]]
        if (capture.get("identity_verified") is not True or page.get("identity_verified") is not True
                or capture["bvid"] != identity["bvid"] or bvid is not None and capture["bvid"] != bvid
                or capture["aid"] != identity["aid"] or type(capture["aid"]) is not int
                or capture["cid"] != page["cid"] or capture["duration"] != page["duration"]
                or capture["source"] != "audio_asr" or capture["model"] != "SenseVoiceSmall INT8"
                or capture["timing_basis"] != "audio_windows_not_word_alignment"
                or not isinstance(capture["sha256"], str) or not re.fullmatch(r"[0-9a-f]{64}", capture["sha256"])
                or capture["start"] != 0 or type(capture["end"]) not in (int, float)
                or not math.isfinite(capture["end"]) or not 0 < capture["end"] <= MAX_AUDIO_SECONDS + .05
                or capture["end"] > page["duration"] + .1
                or type(capture["partial"]) is not bool or type(capture["truncated"]) is not bool
                or ((capture["end"] + .1 < page["duration"] or capture["truncated"]) and not capture["partial"])
                or (capture["partial"] and evidence.get("partial") is not True)):
            raise ValueError()
        total += capture["end"]
    if total > MAX_AUDIO_SECONDS + .1 or sum(len(s["text"]) for s in segments) > MAX_AUDIO_CHARACTERS:
        raise ValueError()
    ids = [s["id"] for s in evidence["segments"]]
    if len(ids) != len(set(ids)):
        raise ValueError()
    for segment in segments:
        capture = by_page[segment["page"]]
        if (not re.fullmatch(r"A[1-9][0-9]*", segment["id"])
                or type(segment["start"]) not in (int, float) or type(segment["end"]) not in (int, float)
                or not math.isfinite(segment["start"]) or not math.isfinite(segment["end"])
                or not 0 <= segment["start"] <= segment["end"] <= capture["end"] + .05
                or not isinstance(segment["text"], str) or not segment["text"].strip()):
            raise ValueError()
