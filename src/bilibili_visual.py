"""Bounded video-element frames; pixels live only until the model request finishes."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import time

from PIL import Image

from .bilibili_connector import BilibiliConnectorError

MAX_FRAMES = 6
MAX_FRAME_BYTES = 256 * 1024
MAX_SIDE = 640


def frame_pixels(data_url: str) -> tuple[bytes, int, int]:
    """Decode before accepting a frame; never accept remote image URLs or page shots."""
    prefix = "data:image/jpeg;base64,"
    try:
        if not isinstance(data_url, str) or not data_url.startswith(prefix) or len(data_url) > MAX_FRAME_BYTES * 4 // 3 + 100:
            raise ValueError()
        raw = base64.b64decode(data_url[len(prefix):], validate=True)
        if not 0 < len(raw) <= MAX_FRAME_BYTES:
            raise ValueError()
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != "JPEG" or not (16 <= image.width <= MAX_SIDE and 16 <= image.height <= MAX_SIDE):
                raise ValueError()
            size = image.size
            image.verify()
        return raw, *size
    except (ValueError, OSError, TypeError) as exc:
        raise BilibiliConnectorError("视频帧格式或尺寸不符合预算") from exc


def sample_times(duration: float) -> list[float]:
    if not math.isfinite(duration) or duration <= 0:
        return []
    return sorted({round(min(max(duration * ratio, 0.05), max(0.05, duration - 0.1)), 2)
                   for ratio in (0.15, 0.50, 0.85)})


# Evaluate synchronously: CDP must keep pumping intercepted media requests while seeking.
FRAME_SCRIPT = r"""JSON.stringify((() => {
  const expected = EXPECTED_IDENTITY;
  const data = window.__INITIAL_STATE__?.videoData;
  const page = data?.pages?.find(p => Number(p.page) === expected.page);
  if (!data || data.bvid !== expected.bvid || Number(data.aid) !== expected.aid ||
      Number(new URL(location.href).searchParams.get('p') || 1) !== expected.page ||
      Number(page?.cid) !== expected.cid || Number(page?.duration) !== expected.duration)
    return {status:'identity_error'};
  const video = document.querySelector('.bpx-player-video-wrap video, .bilibili-player-video video');
  if (!video || !video.isConnected || video.readyState < 1) return {status:'waiting'};
  video.muted = true; video.pause();
  if (!Number.isFinite(video.duration) || Math.abs(video.duration - expected.duration) > 3)
    return {status:'duration_error'};
  const target = TARGET_SECONDS;
  if (window.__aikeFrameTarget !== target) {
    window.__aikeFrameTarget = target;
    window.__aikeFrameReady = false;
    video.addEventListener('seeked', () => { window.__aikeFrameReady = true; }, {once:true});
    video.currentTime = target;
    return {status:'waiting'};
  }
  if (video.seeking || !window.__aikeFrameReady || video.readyState < 2 || Math.abs(video.currentTime-target) > 0.4)
    return {status:'waiting'};
  if (video.videoWidth < 16 || video.videoHeight < 16) return {status:'waiting'};
  const scale = Math.min(1, 640/video.videoWidth, 640/video.videoHeight);
  const canvas = document.createElement('canvas');
  canvas.width = Math.floor(video.videoWidth*scale); canvas.height = Math.floor(video.videoHeight*scale);
  try {
    const ctx = canvas.getContext('2d');
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    const bytes = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
    let lo = 255, hi = 0;
    for (let i=0; i<bytes.length; i+=64) {
      const l = (bytes[i]+bytes[i+1]+bytes[i+2])/3; lo = Math.min(lo,l); hi = Math.max(hi,l);
    }
    if (hi-lo < 5) return {status:'blank_frame'};
    return {status:'captured', time:video.currentTime, data_url:canvas.toDataURL('image/jpeg',0.72)};
  } catch (_) { return {status:'canvas_unavailable'}; }
})())"""


def capture_video_frames(browser, session: str, video: dict, pump, *, timeout: float = 18) -> dict:
    page = video["pages"][0]
    expected = {"bvid": video["bvid"], "aid": video["aid"], "page": page["page"],
                "cid": page["cid"], "duration": page["duration"]}
    frames, images, hashes = [], [], set()
    deadline = time.monotonic() + timeout
    status = "unavailable"
    targets = sample_times(page["duration"])
    for index, target in enumerate(targets):
        # Reserve time for later samples when one seek never becomes ready.
        sample_deadline = time.monotonic() + max(0, deadline - time.monotonic()) / (len(targets) - index)
        script = FRAME_SCRIPT.replace("EXPECTED_IDENTITY", json.dumps(expected)).replace("TARGET_SECONDS", str(target))
        while time.monotonic() < sample_deadline:
            pump()
            try:
                reply = browser.call("Runtime.evaluate", {"expression": script, "returnByValue": True}, session,
                                     timeout=max(0.1, min(3, sample_deadline - time.monotonic())))
            except BilibiliConnectorError:
                status = "control_unavailable"
                break
            try:
                value = reply.get("result", {}).get("value")
                if not isinstance(value, str) or len(value) > MAX_FRAME_BYTES * 2:
                    raise ValueError()
                result = json.loads(value)
                if not isinstance(result, dict):
                    raise ValueError()
                status = result.get("status", "unavailable")
                if status == "identity_error":
                    return {"status": "identity_error", "frames": [], "images": []}
                if status == "captured":
                    raw, width, height = frame_pixels(result["data_url"])
                    actual = result["time"]
                    if type(actual) not in (int, float) or not math.isfinite(actual) or abs(actual - target) > 0.4:
                        raise ValueError()
                    digest = hashlib.sha256(raw).hexdigest()
                    if digest not in hashes:
                        hashes.add(digest)
                        frame_id = f"P{page['page']}F{index + 1}"
                        frames.append({"id": frame_id, **expected, "time": actual, "width": width, "height": height,
                                       "sha256": digest, "bytes": len(raw), "identity_verified": True})
                        images.append({"id": frame_id, "data_url": result["data_url"]})
                    break
                if status != "waiting":
                    break
            except (KeyError, ValueError, TypeError, BilibiliConnectorError):
                status = "invalid_frame"
                break
            row = browser.receive(timeout=min(0.1, max(0.01, sample_deadline - time.monotonic())))
            if row and "method" in row:
                browser.events.append(row)
    return {"status": "sampled" if frames else status, "frames": frames, "images": images}


def validate_owner_images(images: list, evidence: list) -> list[dict]:
    """Bind owner's current-message image pixels independently of video frame evidence."""
    if not isinstance(images, list) or not isinstance(evidence, list) or not 1 <= len(images) <= 2 or len(images) != len(evidence):
        raise BilibiliConnectorError("主人附图与实际图片数量不一致")
    blocks = []
    for index, (image, fact) in enumerate(zip(images, evidence), 1):
        raw, width, height = frame_pixels(image.get("data_url"))
        if (image.get("id") != fact.get("id") or fact.get("id") != "I" + str(index)
                or hashlib.sha256(raw).hexdigest() != fact.get("sha256")
                or (width, height) != (fact.get("width"), fact.get("height")) or len(raw) != fact.get("bytes")
                or type(fact.get("message_index")) is not int or not 1 <= fact["message_index"] <= 20
                or type(fact.get("first_frame_only")) is not bool):
            raise BilibiliConnectorError("主人附图与来源证据指纹不一致")
        blocks.extend([{"type": "text", "text": f"主人本轮第 {fact['message_index']} 条消息的图片/图片表情包 {fact['id']}。仅提供静态首帧，不能推测动画后续。"},
                       {"type": "image_url", "image_url": {"url": image["data_url"], "detail": "high"}}])
    return blocks


def validate_visual_images(images: list, evidence: dict) -> list[dict]:
    """Bind each submitted image's bytes to timestamped evidence, in a fixed order."""
    frames = evidence.get("frames", [])
    if not isinstance(images, list) or not 1 <= len(images) <= MAX_FRAMES or len(images) != len(frames):
        raise BilibiliConnectorError("图片与画面证据数量不一致")
    blocks = []
    for image, frame in zip(images, frames):
        raw, width, height = frame_pixels(image.get("data_url"))
        if (image.get("id") != frame.get("id") or hashlib.sha256(raw).hexdigest() != frame.get("sha256")
                or (width, height) != (frame.get("width"), frame.get("height")) or len(raw) != frame.get("bytes")):
            raise BilibiliConnectorError("图片与画面证据指纹不一致")
        blocks.extend([{"type": "text", "text": f"视频抽帧 {frame['id']}，P{frame['page']}，{frame['time']:.2f} 秒。"},
                       {"type": "image_url", "image_url": {"url": image["data_url"], "detail": "high"}}])
    return blocks
