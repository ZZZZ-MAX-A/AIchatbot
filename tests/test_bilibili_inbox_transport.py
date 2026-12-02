from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import httpx

from src.bilibili_connector import BilibiliBinding, BilibiliConnectorError, PrivateMessageResult
from src.bilibili_inbox_transport import (
    DirectInboxClient, InboxApiBlocked, InboxHttpTransport, direct_inbox_client, session_cookies,
)

BINDING = BilibiliBinding("aike", "aike", "101", "202")
NAV = "https://api.bilibili.com/x/web-interface/nav"
INBOX = "https://api.vc.bilibili.com/svr_sync/v1/svr_sync/fetch_session_msgs"


def cookie_rows():
    return [{"name": name, "value": value, "domain": ".bilibili.com", "path": "/", "expires": -1}
            for name, value in (("SESSDATA", "SYNTHETIC_SESSION"), ("bili_jct", "a" * 32), ("buvid3", "SYNTHETIC_DEVICE"))]


class DirectInboxTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)
        self.browser = MagicMock()
        self.browser.call.return_value = {"cookies": cookie_rows()}

    def test_cookie_read_uses_no_target_navigation_or_persistent_store(self):
        result = session_cookies(self.browser)
        self.browser.call.assert_called_once_with("Storage.getCookies")
        self.assertEqual(result.get("SESSDATA"), "SYNTHETIC_SESSION")
        self.assertEqual(list(self.home.iterdir()), [])

    def test_missing_expired_duplicate_or_invalid_session_is_rejected(self):
        cases = [[], cookie_rows()[1:], [{**row, "expires": 1} for row in cookie_rows()],
                 cookie_rows() + [cookie_rows()[0]],
                 [{**row, "value": "secret;other=bad"} for row in cookie_rows()],
                 [{**row, "domain": ".outside.test"} for row in cookie_rows()]]
        for rows in cases:
            self.browser.call.return_value = {"cookies": rows}
            with self.subTest(rows=len(rows)), self.assertRaises(BilibiliConnectorError):
                session_cookies(self.browser)

    def test_unrelated_browser_cookies_do_not_reach_http(self):
        self.browser.call.return_value = {"cookies": [*cookie_rows(),
            {"name": "OTHER_SECRET", "value": "private", "domain": ".bilibili.com", "path": "/"},
            {"name": "SESSDATA", "value": "other-session", "domain": "api.vc.bilibili.com", "path": "/"}]}
        cookies = session_cookies(self.browser)
        self.assertNotIn("OTHER_SECRET", cookies)
        self.assertEqual(len(cookies), 3)

    def client(self, handler):
        client = DirectInboxClient(BINDING, session_cookies(self.browser), home=self.home,
                                   transport=httpx.MockTransport(handler))
        self.addCleanup(client.close)
        return client

    def test_direct_authenticated_receive_without_browser_pages(self):
        seen = []
        def handler(request):
            seen.append(request)
            self.assertIn("SESSDATA=SYNTHETIC_SESSION", request.headers["cookie"])
            self.assertEqual(request.headers["referer"], "https://message.bilibili.com/")
            if request.url.path.endswith("/nav"):
                return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "mid": 101}})
            return httpx.Response(200, json={"code": 0, "data": {"messages": [], "has_more": 0}})
        client = self.client(handler)
        self.assertEqual(client.account().mid, BINDING.aike_mid)
        response = client._client.get(INBOX, params={"talker_id": "202", "session_type": 1, "size": 50})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(seen), 2)
        self.browser.call.assert_called_once_with("Storage.getCookies")
        client.close()
        self.assertEqual(len(client._client.cookies), 0)

    def test_direct_send_keeps_sender_owner_csrf_mutual_relation_and_delivery_ledger(self):
        sends = []
        def handler(request):
            if request.method == "POST":
                sends.append(request)
                self.assertIn(b"csrf=" + b"a" * 32, request.content)
                return httpx.Response(200, json={"code": 0})
            if request.url.path.endswith("/nav"):
                return httpx.Response(200, json={"code": 0, "data": {"isLogin": True, "mid": 101}})
            return httpx.Response(200, json={"code": 0, "data": {"attribute": 6}})
        client = self.client(handler)
        with patch("src.bilibili_connector._device_id", return_value="WEB-SYNTHETIC"):
            sent = client.send_private_message(BINDING, "合成测试回复", dry_run=False, delivery_key="test-once")
            with self.assertRaises(BilibiliConnectorError):
                client.send_private_message(BINDING, "合成测试回复", dry_run=False, delivery_key="test-once")
        self.assertTrue(sent.sent)
        self.assertEqual(len(sends), 1)
        self.assertTrue((self.home / "deliveries.sqlite3").is_file())

    def test_other_routes_owner_changes_and_duplicate_queries_never_reach_network(self):
        network = MagicMock()
        transport = InboxHttpTransport(BINDING, transport=network)
        self.addCleanup(transport.close)
        for request in (
            httpx.Request("GET", "https://outside.test/x/web-interface/nav"),
            httpx.Request("GET", "http://api.bilibili.com/x/web-interface/nav"),
            httpx.Request("GET", "https://api.bilibili.com/x/relation?fid=999"),
            httpx.Request("GET", INBOX, params={"talker_id": "999", "session_type": 1, "size": 50}),
            httpx.Request("GET", INBOX, params=[("talker_id", "202"), ("talker_id", "999"), ("session_type", "1"), ("size", "50")]),
            httpx.Request("POST", "https://api.vc.bilibili.com/web_im/v1/web_im/send_msg", data={"msg[sender_uid]": "101", "msg[receiver_id]": "999", "csrf": "secret"}),
            httpx.Request("GET", "https://api.bilibili.com/x/web-interface/view?bvid=BV1xx411c7mD"),
        ):
            with self.subTest(url=str(request.url)), self.assertRaises(httpx.RequestError):
                transport.handle_request(request)
        network.handle_request.assert_not_called()

    def test_native_picker_catalogue_is_read_only_and_exactly_pinned(self):
        seen=[]
        client=self.client(lambda request: (seen.append(request) or httpx.Response(200,json={"code":0,"data":{"packages":[]}})))
        url="https://api.bilibili.com/x/emote/user/panel/web"
        self.assertEqual(client._client.get(url,params={"business":"reply"}).status_code,200)
        for params in ({"business":"dynamic"}, {"business":"reply","extra":"value"}):
            with self.assertRaises(httpx.RequestError):
                client._client.get(url,params=params)
        with self.assertRaises(httpx.RequestError):
            client._client.post(url,data={"business":"reply"})
        self.assertEqual(len(seen),1)

    def test_redirects_do_not_forward_cookies_and_blocked_requests_are_not_retried(self):
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(302, headers={"location": "https://outside.test/", "set-cookie": "secret=private"})
        client = self.client(handler)
        response = client._client.get(NAV)
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("set-cookie", response.headers)
        self.assertEqual(len(seen), 1)
        for status, payload in ((412, {}), (429, {}), (200, {"code": -352}), (200, {"code": -412})):
            network = MagicMock(wraps=httpx.MockTransport(lambda request: httpx.Response(status, json=payload)))
            transport = InboxHttpTransport(BINDING, transport=network)
            with self.assertRaises(InboxApiBlocked):
                transport.handle_request(httpx.Request("GET", NAV))
            self.assertEqual(network.handle_request.call_count, 1)
            transport.close()

    def test_response_size_is_bounded(self):
        client = self.client(lambda request: httpx.Response(200, content=b"x" * (2097152 + 1)))
        with self.assertRaises(httpx.RequestError):
            client._client.get(NAV)

    def test_context_reads_cookies_without_opening_browser_and_verifies_account(self):
        context = MagicMock()
        context.__enter__.return_value = self.browser
        self.browser.call.side_effect = lambda method: {"cookies": cookie_rows()} if method == "Storage.getCookies" else {"userAgent": "SyntheticBrowser/1"}
        with patch("src.bilibili_inbox_transport.BrowserCDP", return_value=context), \
             patch("src.bilibili_inbox_transport.PersistentBrowser") as manager, \
             patch("src.bilibili_inbox_transport.controller_lock", side_effect=lambda *_: _nothing()), \
             patch("src.bilibili_inbox_transport.DirectInboxClient") as client_class:
            client_class.return_value.account.return_value = type("Account", (), {"is_login": True, "mid": "101"})()
            with direct_inbox_client(BINDING, self.home):
                pass
            manager.return_value.open.assert_not_called()
            client_class.return_value.close.assert_called_once()
            self.assertEqual([call.args[0] for call in self.browser.call.call_args_list], ["Storage.getCookies", "Browser.getVersion"])
            client_class.return_value.account.return_value.mid = "999"
            with self.assertRaises(BilibiliConnectorError):
                with direct_inbox_client(BINDING, self.home):
                    self.fail("wrong account reached receive")

    def test_closed_browser_never_reopens_or_falls_back_to_page_transport(self):
        with patch("src.bilibili_inbox_transport.BrowserCDP", side_effect=BilibiliConnectorError("not connected")), \
             patch("src.bilibili_inbox_transport.PersistentBrowser") as manager, \
             patch("src.bilibili_inbox_transport.controller_lock", side_effect=lambda *_: _nothing()), \
             patch("src.bilibili_inbox_transport.DirectInboxClient") as client:
            with self.assertRaises(BilibiliConnectorError):
                with direct_inbox_client(BINDING, self.home):
                    self.fail("closed browser reached receive")
            manager.return_value.open.assert_not_called()
            client.assert_not_called()

    def test_account_rate_limit_becomes_existing_inbox_backoff_signal(self):
        from src.bilibili_inbox import inbox_browser, InboxBlocked
        @contextmanager
        def blocked(*args):
            raise InboxApiBlocked("synthetic")
            yield
        with patch("src.bilibili_inbox.direct_inbox_client", side_effect=blocked):
            with self.assertRaises(InboxBlocked):
                with inbox_browser(BINDING, self.home):
                    self.fail("blocked account reached receive")


@contextmanager
def _nothing():
    yield


if __name__ == "__main__":
    unittest.main()
