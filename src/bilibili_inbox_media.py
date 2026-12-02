"""Bounded owner-shared media; no arbitrary URLs, automatic replay or public content logs."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
import io
import re
from urllib.parse import urlsplit
import uuid

import httpx
from PIL import Image, ImageOps

from .bilibili_connector import BilibiliClient, BilibiliConnectorError

BV_PATTERN = r"BV[0-9A-Za-z]{10}"
MAX_OWNER_IMAGES = 2
MAX_IMAGE_DOWNLOAD = 2 * 1024 * 1024
# This exact native token was verified in the bound owner's actual Bilibili message.
# Add tokens only after checking the platform catalogue or an actual platform message.
NATIVE_EMOTES = {"[脱单doge]": "带爱心的 doge，常用于亲近、俏皮或打趣；含义仍须结合语境"}


def video_failure_explanation(result):
    """Describe a completed failure without inventing a source or a pending job."""
    status, code = result.get("status"), result.get("failure_code", "")
    if status in {"summarized", "not_recommended"}:
        return ""
    if status == "deferred":
        return "这批只处理一个视频，其余视频本次未处理，也没有排队继续读取。"
    reasons = {
        "subtitle_quote_mismatch": "已取得视频材料，但我生成的总结引用与对应字幕或语音转写原文对不上，这次总结没有通过核对。",
        "subtitle_quote_invalid": "已取得视频材料，但我生成的总结没有给出格式合格的字幕或语音转写引用，这次总结没有通过核对。",
        "subtitle_segment_unknown": "已取得视频材料，但我生成的总结引用了本次材料中不存在的字幕或语音转写段落，这次总结没有通过核对。",
        "owner_video_resolve_failed": "这次没能解析视频卡片或链接，尚未进入视频内容读取。",
        "owner_video_session_failed": "这次连接专用浏览器读取会话失败，没有取得可用的视频理解结果。",
        "owner_video_detail_failed": "这次读取视频详情失败，没有完成视频内容读取。",
        "owner_video_evidence_failed": "这次获取或校验视频内容材料失败，没有得到可用的视频理解结果。",
        "owner_video_summary_failed": "这次视频理解步骤出错，没有得到可用的总结。",
        "owner_video_report_failed": "这次保存视频处理结果失败，不能采用本次理解结果。",
    }
    reason = reasons.get(code)
    if reason is None and isinstance(code, str) and code.startswith("model_"):
        reason = "已取得视频材料，但本次理解模型请求或返回结果异常，没有得到可用的总结。"
    if reason is None and isinstance(code, str) and code.startswith("frame_"):
        reason = "已取得视频材料，但总结中的画面引用没有通过核对，本次总结不能采用。"
    if reason is None and status in {"source_mismatch", "source_uncertain"}:
        reason = "这次未能确认所读内容与视频来源一致，已停止采用本次总结；这不表示视频仍在加载。"
    if reason is None and status == "metadata_only":
        reason = "这次只取得视频标题或简介，没有取得足以理解内容的字幕、语音转写或画面依据。"
    if reason is None and status == "source_error":
        reason = "这次字幕等内容来源读取失败，没有得到可用的视频理解结果。"
    if reason is None and result.get("source_status") == "available":
        reason = "已取得视频材料，但本次总结没有通过内容或格式校验，暂不能采用；具体失败阶段已记录。"
    if reason is None:
        reason = "这次视频处理发生异常，没有得到可用的理解结果；具体原因尚未定位，已记录诊断。"
    return reason + "本次处理已结束，不是在等待加载。"


def reply_with_video_failures(draft, video_inputs, *, limit=300):
    """Keep the actual failure visible even if the model uses vague waiting language."""
    explanations = list(dict.fromkeys(filter(None, (video_failure_explanation(v) for v in video_inputs))))
    if not explanations:
        return draft
    notice = "\n".join(explanations)
    misleading = ("还没", "还在", "尚未", "没看完", "未看完", "没读完", "未读完", "没理解完", "未理解完",
                  "加载", "稍后", "等会", "待会", "再告诉", "看不懂", "没看懂", "没理解", "理解稳")
    if any(word in draft for word in misleading) or len(draft + "\n" + notice) > limit:
        return notice
    return draft + "\n" + notice


def safe_image_url(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 2048 or any(ord(c) < 33 for c in value):
        raise ValueError("Invalid owner image URL")
    value = "https:" + value if value.startswith("//") else value
    try:
        url = urlsplit(value)
        if (url.scheme != "https" or url.username or url.password or url.port not in (None, 443)
                or url.hostname not in {"message.biliimg.com", "i0.hdslb.com", "i1.hdslb.com", "i2.hdslb.com"}
                or not url.path.startswith("/bfs/") or url.fragment):
            raise ValueError()
    except ValueError:
        raise ValueError("Invalid owner image URL") from None
    return value


def text_video_refs(text):
    """Canonical BVs and bounded b23 links only; never navigate arbitrary message URLs."""
    found = []
    for match in re.finditer(r"https?://[^\s<>\"'，。！？]+", text):
        try:
            url = urlsplit(match.group().rstrip(").,;）]"))
            if url.username or url.password or url.port not in (None, 80, 443):
                continue
            video = re.fullmatch(r"/video/(" + BV_PATTERN + r")/?", url.path)
            if url.hostname in {"www.bilibili.com", "m.bilibili.com", "bilibili.com"} and video:
                ref = {"bvid": video[1]}
            elif url.hostname == "b23.tv" and re.fullmatch(r"/[A-Za-z0-9]{1,24}/?", url.path):
                ref = {"short_url": "https://b23.tv" + url.path}
            else:
                continue
            if ref not in found:
                found.append(ref)
        except ValueError:
            continue
    for match in re.finditer(r"(?<![A-Za-z0-9_:/?=.#])(" + BV_PATTERN + r")(?![A-Za-z0-9_])", text):
        ref = {"bvid": match[1]}
        if ref not in found:
            found.append(ref)
    return found[:10]


def normalize_media(kind, body):
    if kind == 1:
        text = body["content"]
        refs = text_video_refs(text)
        emotes = [token for token in NATIVE_EMOTES if token in text]
        return {**({"videos": refs} if refs else {}), **({"emotes": emotes} if emotes else {})}
    if kind == 7 and type(body.get("source")) is int and body["source"] == 5:
        bvid = body.get("bvid")
        if isinstance(bvid, str) and re.fullmatch(BV_PATTERN, bvid):
            return {"videos": [{"bvid": bvid}], "media_text": "[主人分享的视频卡片] https://www.bilibili.com/video/" + bvid}
        aid = body.get("id")
        if type(aid) is int and 0 < aid < 2**63:
            return {"videos": [{"aid": aid}], "media_text": "[主人分享的视频卡片，尚待读取内容]"}
    if kind in {2, 6}:
        try:
            url = safe_image_url(body.get("url"))
        except ValueError:
            return {}
        return {"image": {"url": url}, "media_text": "[主人发来图片或图片表情包，是否读到内容以本轮附图结果为准]"}
    return {}


def resolve_video_ref(ref):
    if isinstance(ref.get("bvid"), str) and re.fullmatch(BV_PATTERN, ref["bvid"]):
        return {"bvid": ref["bvid"]}
    if type(ref.get("aid")) is int and 0 < ref["aid"] < 2**63:
        return {"aid": ref["aid"]}
    short = ref.get("short_url")
    if not isinstance(short, str) or not re.fullmatch(r"https://b23\.tv/[A-Za-z0-9]{1,24}/?", short):
        raise BilibiliConnectorError("主人视频链接格式无效")
    # No account cookies, automatic redirects or retries on the short-link resolver.
    with httpx.Client(timeout=12, trust_env=False, follow_redirects=False) as client:
        with client.stream("GET", short) as response:
            if response.status_code not in {301, 302, 303, 307, 308}:
                raise BilibiliConnectorError("视频短链暂时无法解析")
            targets = text_video_refs(response.headers.get("location", ""))
    if len(targets) != 1 or "bvid" not in targets[0]:
        raise BilibiliConnectorError("视频短链目标未通过平台校验")
    return targets[0]


def load_owner_images(messages, *, binding=None, home=None, should_stop=lambda: False):
    """Read only this batch's actual inbound images; never fetch model-generated URLs."""
    images, evidence, status = [], [], []
    available = [(index, m["image"]) for index, m in enumerate(messages, 1)
                 if not m.get("unavailable") and isinstance(m.get("image"), dict)]
    headers = {"User-Agent": BilibiliClient.USER_AGENT, "Referer": "https://message.bilibili.com/"}
    if available and binding is not None:
        try:
            from .bilibili_browser import BrowserCDP, PersistentBrowser, controller_lock
            manager = PersistentBrowser(binding, home=home)
            with controller_lock(manager.lock), BrowserCDP(manager.profile) as browser:
                user_agent = browser.call("Browser.getVersion").get("userAgent")
            if (not isinstance(user_agent, str) or not 1 <= len(user_agent) <= 512
                    or any(ord(c) < 32 for c in user_agent)):
                raise ValueError()
            headers["User-Agent"] = user_agent
        except Exception:
            return [], [], [{"message_index": index, "status": "unavailable", "failure_code": "image_session_unavailable"}
                            for index, _ in available]
    for index, item in available[:MAX_OWNER_IMAGES]:
        if should_stop():
            break
        failure_code = "image_url_invalid"
        http_status = None
        try:
            url = safe_image_url(item.get("url"))
            failure_code = "image_request_failed"
            with httpx.Client(timeout=15, trust_env=False, follow_redirects=False, headers=headers) as client:
                with client.stream("GET", url) as response:
                    http_status = response.status_code
                    if response.status_code != 200:
                        failure_code = "image_http_rejected"
                        raise ValueError()
                    raw = bytearray()
                    for chunk in response.iter_bytes(chunk_size=65536):
                        if len(raw) + len(chunk) > MAX_IMAGE_DOWNLOAD:
                            failure_code = "image_download_too_large"
                            raise ValueError()
                        raw.extend(chunk)
            failure_code = "image_decode_invalid"
            with Image.open(io.BytesIO(raw)) as source:
                if source.format not in {"JPEG", "PNG", "GIF", "WEBP"}:
                    raise ValueError()
                failure_code = "image_dimensions_invalid"
                if not 1 <= source.width * source.height <= 16_000_000:
                    raise ValueError()
                failure_code = "image_decode_invalid"
                animated = getattr(source, "is_animated", False)
                source.seek(0)
                image = ImageOps.exif_transpose(source).convert("RGB")
                image.thumbnail((640, 640))
                if min(image.size) < 16:
                    raise ValueError()
                encoded = io.BytesIO()
                image.save(encoded, format="JPEG", quality=75)
                pixels = encoded.getvalue()
                if len(pixels) > 256 * 1024:
                    raise ValueError()
                identity = "I" + str(len(images) + 1)
                evidence.append({"id": identity, "message_index": index, "width": image.width,
                                 "height": image.height, "bytes": len(pixels),
                                 "sha256": hashlib.sha256(pixels).hexdigest(), "first_frame_only": animated})
                images.append({"id": identity, "data_url": "data:image/jpeg;base64," + base64.b64encode(pixels).decode("ascii")})
                status.append({"message_index": index, "status": "attached", "id": identity})
        except Exception:
            status.append({"message_index": index, "status": "unavailable", "failure_code": failure_code,
                           **({"http_status": http_status} if http_status is not None else {})})
    for index, _ in available[MAX_OWNER_IMAGES:]:
        status.append({"message_index": index, "status": "deferred"})
    return images, evidence, status


def read_owner_video(binding, home, model, ref, *, scope=None, should_stop=lambda: False):
    from .bilibili_browser import BrowserCommandError
    from .bilibili_diagnostics import DiagnosticLog
    diagnostics = DiagnosticLog(home / "logs")
    progress = {"step": "owner_video_resolve"}
    diagnostics.record("run_start", "owner_video")
    try:
        result = _read_owner_video(binding, home, model, ref, scope=scope, should_stop=should_stop,
                                  diagnostics=diagnostics, progress=progress)
        diagnostics.record("run_end", "owner_video", outcome="ok" if result["status"] in
                           {"summarized", "not_recommended"} else "unavailable")
        result["trace_id"] = diagnostics.trace_id
        return result
    except Exception as exc:
        fields = {"failure_step": progress["step"], "failure_code": progress["step"] + "_failed"}
        if isinstance(exc, BrowserCommandError):
            fields.update(cdp_method=exc.method, cdp_failure=exc.failure, cdp_code=exc.code)
        diagnostics.record("validation_failed", "owner_video", outcome="source_error", **fields)
        diagnostics.record("run_end", "owner_video", outcome="unavailable")
        return {"status": "unavailable", "failure_code": fields["failure_code"], "trace_id": diagnostics.trace_id}


def _read_owner_video(binding, home, model, ref, *, scope, should_stop, diagnostics, progress):
    from .bilibili_browser import PersistentBrowser
    from .bilibili_browser_browse import browser_browse_client
    from .bilibili_browse import save_report, summarize_video
    from .bilibili_daily_note import BilibiliDailyNoteStore
    if should_stop():
        return {"status": "cancelled"}
    target = resolve_video_ref(ref)
    progress["step"] = "owner_video_session"
    manager = PersistentBrowser(binding, home=home)
    # The inbox never opens or activates a browser. Reuse the existing hidden-page reader.
    from .bilibili_persona import load_persona_configuration
    audio_enabled = getattr(load_persona_configuration(), "enable_bilibili_audio_recognition", False)
    options = {"audio_enabled": True} if audio_enabled else {}
    with browser_browse_client(None, binding, manager=manager, short_locks=True, diagnostics=diagnostics,
                              **options) as browser:
        progress["step"] = "owner_video_detail"
        if "bvid" not in target:
            data = browser.get("/x/web-interface/view", target)
            target = resolve_video_ref({"bvid": data.get("bvid")})
        video = browser.detail({**target, "sources": ["owner_message"]})
        if should_stop():
            return {"status": "cancelled"}
        progress["step"] = "owner_video_evidence"
        evidence = browser.evidence(video)
        if should_stop():
            return {"status": "cancelled"}
        progress["step"] = "owner_video_summary"
        result = summarize_video(browser, model, video, evidence)
        progress["step"] = "owner_video_report"
        good = result["status"] in {"summarized", "not_recommended"}
        report = {"created_at": datetime.now(timezone.utc).isoformat(), "run_id": uuid.uuid4().hex,
                  "status": "ok" if good else "error", "mode": "preview", "trigger": "owner_message",
                  "sources": {"owner_message": {"status": "ok", "accepted": 1}}, "candidates": [video],
                  "results": [result], "model": model.model, "usage": list(model.usage), "errors": [],
                  "messages_sent": 0, "diagnostics": browser.diagnostics.public_status()}
        if scope is not None and good:
            try:
                report["daily_note"] = BilibiliDailyNoteStore(home / "daily-note.sqlite3").update(scope, report)
            except Exception:
                report["daily_note"] = {"status": "unavailable"}
        save_report(report, home / "previews")
        answer = {"status": result["status"], "bvid": video["bvid"], "title": video["title"], "url": video["url"]}
        if good:
            answer.update(claims=result["summary"]["claims"], impression=result["summary"].get("viewing_impression", ""),
                          partial=evidence.get("partial") is True,
                          frame_times=[{"page": f["page"], "time": f["time"]} for f in evidence.get("frames", [])],
                          audio_reviewed=False, speech_transcribed=evidence.get("speech_transcribed", False),
                          audio_ranges=[{k: c[k] for k in ("page", "start", "end", "partial")}
                                        for c in evidence.get("audio_capture", []) if c.get("status") == "available"],
                          full_video_understanding=False)
        else:
            answer["failure_code"] = result.get("summary_diagnostic", {}).get("failure_code", "evidence_unavailable")
            answer["source_status"] = result.get("source_status", "unavailable")
            answer["understanding_status"] = "rejected" if answer["source_status"] == "available" else "unavailable"
        return answer
