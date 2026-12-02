"""Fixed-browser subtitles and bounded paused-frame evidence after selection."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext

import httpx

from .bilibili_browser import BrowserCDP, BrowserCommandError, PersistentBrowser, account_status, profile_lock, controller_lock
from .bilibili_browser_probe import capture_player
from .bilibili_browser_transport import BrowserAccountClient
from .bilibili_browse import BrowseClient, integer
from .bilibili_connector import BilibiliConnectorError
from .bilibili_diagnostics import DiagnosticLog, response_facts


class BrowserBrowseClient(BrowseClient):
    subtitle_transport = "persistent_browser_native"

    def __init__(self, account, browser, *, diagnostics, lock=None, audio_enabled=False):
        super().__init__(account, diagnostics=diagnostics)
        self.browser = browser
        self.lock = lock
        self.visual_images = []
        self._visual_pages = []
        self.audio_enabled = audio_enabled
        self._audio_sources = {}

    def close(self):
        self.visual_images.clear()
        self._visual_pages.clear()
        self._audio_sources.clear()
        super().close()

    def evidence(self, video: dict, *, max_pages: int = 2, char_budget: int = 12000) -> dict:
        self.visual_images = []
        self._visual_pages = []
        self._audio_sources = {}
        evidence = super().evidence(video, max_pages=max_pages, char_budget=char_budget)
        frames = [frame for visual in self._visual_pages for frame in visual.get("frames", [])]
        # No pixels enter reports, daily notes or memory. They are kept for this one model request.
        evidence.update(frames=frames, visual_capture=[{"page": v["page"], "status": v["status"],
                                                       "frames": len(v.get("frames", []))} for v in self._visual_pages],
                        audio_reviewed=False, full_video_understanding=False, provenance_version=3,
                        video_identity={"bvid": video["bvid"], "aid": video["aid"]})
        if frames:
            evidence["basis"] = "subtitles_and_frames" if evidence["segments"] else "frames"
        if self.audio_enabled:
            from .bilibili_audio import augment_audio
            augment_audio(evidence, video, self._audio_sources, diagnostics=self.diagnostics)
        return evidence

    def player(self, video: dict, page: dict) -> dict:
        with controller_lock(self.lock) if self.lock is not None else nullcontext():
            return self._player(video, page)

    def _player(self, video: dict, page: dict) -> dict:
        try:
            options = {"with_frames": True}
            if self.audio_enabled:
                options["with_audio"] = True
            captured = capture_player(self.browser, video["bvid"], page["page"], self.diagnostics, **options)
        except BrowserCommandError as exc:
            self.diagnostics.record("http_error", "player", outcome="source_error", cdp_method=exc.method,
                                    cdp_failure=exc.failure, cdp_code=exc.code)
            raise
        self.diagnostics.record("check", "player", check="response_structure", ok=captured["reason"] == "captured",
                                capture_reason=captured["reason"], **{key: captured[key] for key in
                                ("page_http_status", "native_player_requests", "blocked_requests") if key in captured})
        if captured["reason"] != "captured":
            raise BilibiliConnectorError("固定浏览器未返回可用的原生字幕信息，未重试或回退接口")
        native = captured["video"]
        native_page = native["pages"][0]
        data = captured["player"]
        matches = (native["bvid"] == video["bvid"] and native["aid"] == video["aid"]
                   and native_page["cid"] == page["cid"] and native_page["page"] == page["page"]
                   and native_page["duration"] == page["duration"]
                   and data.get("bvid") == video["bvid"] and integer(data.get("aid")) == video["aid"]
                   and integer(data.get("cid")) == page["cid"])
        self.diagnostics.record("check", "player", check="player_identity", ok=matches)
        if not matches:
            raise BilibiliConnectorError("网页元数据、候选详情与字幕播放身份不一致")
        visual = captured.get("visual", {"status": "unavailable", "frames": [], "images": []})
        if visual["status"] == "identity_error":
            raise BilibiliConnectorError("抽帧期间网页视频身份发生变化")
        self._visual_pages.append({k: v for k, v in {**visual, "page": page["page"]}.items() if k != "images"})
        self.visual_images.extend(visual["images"])
        if self.audio_enabled and captured.get("audio_source"):
            self._audio_sources[page["cid"]] = captured["audio_source"]
        return data


@contextmanager
def browser_browse_client(account, binding, *, manager=None, short_locks=False, diagnostics=None, audio_enabled=False):
    manager = manager if manager is not None else PersistentBrowser(binding)
    with nullcontext() if short_locks else profile_lock(manager.lock):
        with controller_lock(manager.lock) if short_locks else nullcontext():
            manager.prepare()
        diagnostics = diagnostics if diagnostics is not None else DiagnosticLog(manager.home / "logs")
        with BrowserCDP(manager.profile) as browser:
            with controller_lock(manager.lock) if short_locks else nullcontext():
                status, headers, raw = browser.account_response()
            diagnostics.record("http_response", "nav", **response_facts(httpx.Response(status, headers=headers), raw,
                                                                        truncated=False, elapsed_ms=0))
            state, code = account_status(status, raw, binding)
            manager.save_status(state, http_status=status, business_code=code)
            diagnostics.record("check", "nav", check="account_binding", ok=state == "logged_in")
            if state != "logged_in":
                raise BilibiliConnectorError("固定浏览器登录失效、账号不符或检查被拒绝，停止预览")
            lock = manager.lock if short_locks else None
            native_account = BrowserAccountClient(browser, binding, home=manager.home, lock=lock) if account is None else account
            client = BrowserBrowseClient(native_account, browser, diagnostics=diagnostics, lock=lock, audio_enabled=audio_enabled)
            try:
                yield client
            finally:
                client.close()
                if account is None:
                    native_account.close()
