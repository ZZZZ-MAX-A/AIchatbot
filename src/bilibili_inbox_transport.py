"""Direct owner-only inbox HTTP; dedicated Edge cookies remain memory-only."""
from __future__ import annotations

from contextlib import contextmanager
import json
import time
from urllib.parse import parse_qs

import httpx

from .bilibili_browser import BrowserCDP, PersistentBrowser, controller_lock
from .bilibili_browser_transport import INBOX_PATH
from .bilibili_connector import BilibiliClient, BilibiliConnectorError, DeliveryStore

MAX_BYTES = 2 * 1024 * 1024
COOKIE_NAMES = {"SESSDATA", "bili_jct", "buvid3", "buvid4", "DedeUserID", "DedeUserID__ckMd5"}


class InboxApiBlocked(BilibiliConnectorError):
    pass


def session_cookies(browser) -> httpx.Cookies:
    """No targets, navigation, profile decryption or persistent credential cache."""
    response = browser.call("Storage.getCookies")
    rows = response.get("cookies")
    if not isinstance(rows, list):
        raise BilibiliConnectorError("专用浏览器登录信息不可用")
    cookies = httpx.Cookies()
    now = time.time()
    found = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        name, value = row.get("name"), row.get("value")
        domain, path = row.get("domain"), row.get("path")
        # Use only parent-domain account cookies shared by both native API hosts.
        if name not in COOKIE_NAMES or domain != ".bilibili.com" or path != "/":
            continue
        expires = row.get("expires", -1)
        if type(expires) not in (float, int) or (expires > 0 and expires <= now):
            continue
        if (not isinstance(value, str) or not value or len(value) > 4096
                or any(ord(c) < 33 or ord(c) > 126 or c == ";" for c in value)):
            raise BilibiliConnectorError("专用浏览器登录信息格式异常")
        if name in found:
            raise BilibiliConnectorError("专用浏览器登录信息存在歧义")
        found.add(name)
        cookies.set(name, value, domain=domain, path=path)
    if not {"SESSDATA", "bili_jct"} <= found:
        raise BilibiliConnectorError("专用浏览器登录已失效，请重新登录")
    return cookies


class InboxHttpTransport(httpx.BaseTransport):
    """Bounded direct requests only to account checks and the pinned conversation."""

    def __init__(self, binding, *, transport=None):
        binding.validate()
        self.binding = binding
        self.inner = transport if transport is not None else httpx.HTTPTransport(retries=0)

    def handle_request(self, request):
        url, binding = request.url, self.binding
        if url.scheme != "https" or url.port not in (None, 443) or url.userinfo:
            raise httpx.RequestError("Inbox route rejected", request=request)
        params = url.params
        duplicate_query = len(params.multi_items()) != len(params)
        nav = (request.method == "GET" and url.host == "api.bilibili.com"
               and url.path == "/x/web-interface/nav" and not params)
        relation = (request.method == "GET" and url.host == "api.bilibili.com" and url.path == "/x/relation"
                    and not duplicate_query and set(params) == {"fid"} and params["fid"] == binding.owner_mid)
        emotes = (request.method == "GET" and url.host == "api.bilibili.com"
                  and url.path == "/x/emote/user/panel/web" and not duplicate_query
                  and dict(params) == {"business": "reply"})
        inbox = (request.method == "GET" and url.host == "api.vc.bilibili.com" and url.path == INBOX_PATH
                 and not duplicate_query and not set(params) - {"talker_id", "session_type", "size", "end_seqno", "build", "mobi_app"}
                 and params.get("talker_id") == binding.owner_mid and params.get("session_type") == "1"
                 and params.get("size", "").isdigit() and 1 <= int(params["size"]) <= 50
                 and ("end_seqno" not in params or params["end_seqno"].isdigit() and len(params["end_seqno"]) <= 19))
        send = request.method == "POST" and str(url) == BilibiliClient.DM_ENDPOINT
        if send:
            form = parse_qs(request.content.decode("utf-8"), keep_blank_values=True)
            send = (form.get("msg[sender_uid]") == [binding.aike_mid]
                    and form.get("msg[receiver_id]") == [binding.owner_mid]
                    and form.get("msg[receiver_type]") == ["1"] and form.get("msg[msg_type]") == ["1"]
                    and len(form.get("csrf", [])) == 1 and bool(form["csrf"][0]))
        if not (nav or relation or emotes or inbox or send):
            raise httpx.RequestError("Inbox route or owner rejected", request=request)
        response = self.inner.handle_request(request)
        try:
            raw = bytearray()
            for chunk in response.iter_bytes(chunk_size=65536):
                if len(raw) + len(chunk) > MAX_BYTES:
                    raise httpx.RequestError("Inbox response exceeds limit", request=request)
                raw.extend(chunk)
            if response.status_code in {412, 429}:
                raise InboxApiBlocked("私信接口暂时拒绝请求")
            try:
                payload = json.loads(raw)
            except (ValueError, UnicodeError, RecursionError):
                payload = None
            if isinstance(payload, dict) and payload.get("code") in {-412, -352}:
                raise InboxApiBlocked("私信接口暂时拒绝请求")
            # Do not forward provider headers or compressed content metadata after decoding.
            return httpx.Response(response.status_code, content=bytes(raw), request=request,
                                  headers={k: v for k, v in response.headers.items() if k in {"content-type", "date"}})
        finally:
            response.close()

    def close(self):
        self.inner.close()


class DirectInboxClient(BilibiliClient):
    def __init__(self, binding, cookies, *, home, transport=None, user_agent=None):
        binding.validate()
        self.binding = binding
        self._client = httpx.Client(transport=InboxHttpTransport(binding, transport=transport), cookies=cookies,
                                   timeout=httpx.Timeout(20, connect=10), follow_redirects=False, trust_env=False,
                                   headers={"User-Agent": user_agent or self.USER_AGENT,
                                            "Referer": "https://message.bilibili.com/", "Origin": "https://message.bilibili.com"})
        self._owns_client = True
        self.deliveries = DeliveryStore(home / "deliveries.sqlite3")

    @property
    def headers(self):
        return {}

    def _post_private_form(self, form):
        csrf = self._client.cookies.get("bili_jct", domain=".bilibili.com", path="/")
        if not csrf:
            raise BilibiliConnectorError("专用账号登录已失效")
        return self._client.post(self.DM_ENDPOINT, data={**form, "csrf": csrf}, follow_redirects=False)

    def close(self):
        try:
            super().close()
        finally:
            self._client.cookies.clear()


@contextmanager
def direct_inbox_client(binding, home):
    manager = PersistentBrowser(binding, home=home)
    # Do not open/reopen/activate a browser on the frequent inbox polling path.
    with controller_lock(manager.lock):
        with BrowserCDP(manager.profile) as browser:
            cookies = session_cookies(browser)
            version = browser.call("Browser.getVersion")
            agent = version.get("userAgent")
            if not isinstance(agent, str) or not 1 <= len(agent) <= 512 or any(ord(c) < 32 for c in agent):
                agent = None
    client = DirectInboxClient(binding, cookies, home=home, user_agent=agent)
    cookies.clear()
    try:
        account = client.account()
        if not account.is_login or account.mid != binding.aike_mid:
            raise BilibiliConnectorError("私聊接口登录账号与绑定不符")
        yield client
    finally:
        client.close()
