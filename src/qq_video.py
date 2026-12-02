"""Bounded local QQ video preparation; no persona, chat, or memory side effects."""
from __future__ import annotations

import base64
from dataclasses import dataclass
import ipaddress
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import time
from urllib.parse import urljoin, urlsplit

import httpx

MAX_BYTES = 100 * 1024 * 1024
MAX_SECONDS = 300
MAX_FRAMES = 6
MAX_FRAME_BYTES = 512 * 1024


class QQVideoError(RuntimeError):
    """Only fixed diagnostic codes, never a private URL or media content."""

    def __init__(self, code: str, *, reason: str = "", ffmpeg_returncode: int | None = None):
        super().__init__(code)
        self.reason = reason
        self.ffmpeg_returncode = ffmpeg_returncode


@dataclass(frozen=True)
class VideoInfo:
    seconds: float
    has_audio: bool
    has_video: bool = True


def validate_download_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower().rstrip(".")
        if (parsed.scheme != "https" or parsed.username or parsed.password
                or parsed.port not in (None, 443)
                or not any(host == suffix or host.endswith("." + suffix)
                           for suffix in ("qq.com", "qq.com.cn", "qpic.cn"))):
            raise ValueError()
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise ValueError()
    except (ValueError, OSError):
        raise QQVideoError("video_url_rejected") from None
    return url


def save_video(payload: dict, target: Path, *, cache_root: Path) -> None:
    """Read only canonical NapCat results; arbitrary incoming local paths are ignored."""
    if not isinstance(payload, dict):
        raise QQVideoError("video_file_unavailable")
    value = str(payload.get("file") or "").strip()
    if value and "://" not in value:
        try:
            source = Path(value).resolve(strict=True)
            if not source.is_relative_to(cache_root.resolve()) or not source.is_file():
                raise QQVideoError("video_local_path_rejected")
            if not 0 < source.stat().st_size <= MAX_BYTES:
                raise QQVideoError("video_too_large")
            with source.open("rb") as src, target.open("xb") as dst:
                total = 0
                while chunk := src.read(65536):
                    total += len(chunk)
                    if total > MAX_BYTES:
                        raise QQVideoError("video_too_large")
                    dst.write(chunk)
            return
        except OSError:
            # A valid canonical URL can still work if NapCat's cache was evicted.
            pass
    url = str(payload.get("url") or (value if value.startswith("https://") else ""))
    if not url:
        raise QQVideoError("video_file_unavailable")
    deadline = time.monotonic() + 60
    try:
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=15) as client:
            for _ in range(4):
                validate_download_url(url)
                with client.stream("GET", url, headers={"User-Agent": "Mozilla/5.0"}) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        url = urljoin(url, response.headers.get("location", ""))
                        continue
                    response.raise_for_status()
                    length = response.headers.get("content-length")
                    if length and int(length) > MAX_BYTES:
                        raise QQVideoError("video_too_large")
                    total = 0
                    with target.open("wb") as dst:
                        for chunk in response.iter_bytes(65536):
                            total += len(chunk)
                            if total > MAX_BYTES:
                                raise QQVideoError("video_too_large")
                            if time.monotonic() > deadline:
                                raise QQVideoError("video_download_timeout")
                            dst.write(chunk)
                    if not total:
                        raise QQVideoError("video_file_unavailable")
                    return
            raise QQVideoError("video_url_rejected")
    except (httpx.HTTPError, OSError, ValueError):
        raise QQVideoError("video_download_failed") from None


def ffmpeg_executable() -> str:
    # Already installed for ASR; no GPU or new inference environment is needed.
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _input(path: Path) -> list[str]:
    return ["-protocol_whitelist", "file,pipe", "-format_whitelist",
            "mov,mp4,m4a,matroska,webm,avi,mpegts,mpeg,asf,flv,3gp,3g2,mj2,nut,ogg,rm,swf,vob,mxf",
            "-threads", "1", "-i", str(path)]


def _run(args: list[str], timeout=30):
    try:
        return subprocess.run([ffmpeg_executable(), "-nostdin", "-hide_banner", *args],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise QQVideoError("video_decode_failed", reason="ffmpeg_timeout") from None
    except OSError:
        raise QQVideoError("video_decode_failed", reason="ffmpeg_start_failed") from None


def probe_video(path: Path) -> VideoInfo:
    result = _run(_input(path))
    text = result.stderr.decode("utf-8", errors="replace")
    durations = [re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", text)]
    durations.extend(re.finditer(r"duration *= *([0-9]+(?:\.[0-9]+)?)", text, re.IGNORECASE))
    duration_values = []
    for duration in durations:
        if not duration:
            continue
        try:
            if len(duration.groups()) == 3:
                value = sum(float(v) * m for v, m in zip(duration.groups(), (3600, 60, 1)))
            else:
                value = float(duration.group(1))
            if math.isfinite(value) and value > 0:
                duration_values.append(value)
        except (TypeError, ValueError):
            continue
    # Some MOV/MP4 files have no container duration in stream-copy mode. A
    # bounded null decode still discovers the streams and exact decoded time.
    if not duration_values or "Video:" not in text:
        if duration_values and max(duration_values) > MAX_SECONDS:
            raise QQVideoError("video_too_long")
        duration_probe = _run([*_input(path), "-t", str(MAX_SECONDS + 1),
                               "-map", "0:v:0", "-f", "null", "-"], timeout=45)
        decoded_text = duration_probe.stderr.decode("utf-8", errors="replace")
        if duration_probe.returncode or "Video:" not in decoded_text:
            reason = "ffmpeg_decode_failed"
            for marker, category in (("not on whitelist", "container_rejected"),
                                     ("moov atom not found", "mp4_header_missing"),
                                     ("Invalid data found", "invalid_media_data"),
                                     ("Decoder not found", "decoder_unavailable"),
                                     ("Permission denied", "file_access_denied")):
                if marker.lower() in decoded_text.lower():
                    reason = category
                    break
            raise QQVideoError("video_decode_failed", reason=reason,
                               ffmpeg_returncode=duration_probe.returncode)
        decoded_durations = re.findall(r"time=([0-9:.]+)", decoded_text)
        if decoded_durations:
            try:
                parts = [float(part) for part in decoded_durations[-1].split(":")]
                seconds = sum(value * multiplier for value, multiplier in zip(reversed(parts), (1, 60, 3600)))
                if seconds > 0 and math.isfinite(seconds):
                    duration_values.append(seconds)
            except (TypeError, ValueError):
                pass
        if not duration_values:
            raise QQVideoError("video_decode_failed", reason="duration_missing")
        if max(duration_values) > MAX_SECONDS:
            raise QQVideoError("video_too_long")
        return VideoInfo(max(duration_values), "Audio:" in decoded_text, True)
    seconds = max(duration_values)
    if not math.isfinite(seconds) or seconds <= 0:
        raise QQVideoError("video_decode_failed")
    if seconds > MAX_SECONDS:
        raise QQVideoError("video_too_long")
    return VideoInfo(seconds, "Audio:" in text, "Video:" in text)


def frame_times(seconds: float, count=MAX_FRAMES) -> list[float]:
    count = min(MAX_FRAMES, max(0, count))
    if count == 0:
        return []
    if count == 1:
        return [round(seconds / 2, 3)]
    return sorted({round(min(max(seconds * (0.02 + 0.93 * i / (count - 1)), 0),
                             max(0, seconds - 0.05)), 3) for i in range(count)})


def extract_frames(path: Path, directory: Path, info: VideoInfo, *, count=MAX_FRAMES):
    if not info.has_video:
        return []
    frames = []
    for index, seconds in enumerate(frame_times(info.seconds, count)):
        target = directory / f"frame-{index}.jpg"
        result = _run(["-loglevel", "error", "-y", "-ss", str(seconds), *_input(path),
                       "-map", "0:v:0", "-frames:v", "1", "-an", "-sn",
                       "-vf", "scale=960:960:force_original_aspect_ratio=decrease",
                       "-threads", "1", "-q:v", "5", "-update", "1", str(target)], timeout=20)
        if result.returncode or not target.is_file() or not 0 < target.stat().st_size <= MAX_FRAME_BYTES:
            continue
        raw = target.read_bytes()
        if raw.startswith(b"\xff\xd8\xff"):
            frames.append((seconds, "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")))
    return frames
