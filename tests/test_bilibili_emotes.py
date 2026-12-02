from contextlib import contextmanager
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from src.bilibili_connector import BilibiliBinding
from src.bilibili_emotes import _CACHE, native_catalogue, parse_catalogue, reply_choices

BINDING = BilibiliBinding("aike", "aike", "101", "202")


def payload():
    return {"code":0, "data":{"packages":[{"emote":[
        {"text":"[doge]", "type":1, "meta":{"size":1, "alias":"doge"}},
        {"text":"[热词系列_好耶]", "type":1, "meta":{"size":2, "alias":"好耶"}},
        {"text":"[热词系列_妙啊]", "type":1, "meta":{"size":2}},
        {"text":"颜文字", "type":4, "meta":{"size":1}},
        {"text":"[invalid]", "type":1, "meta":{"size":True}},
        {"text":"[bad\nname]", "type":1, "meta":{"size":1}}]}]}}


class NativeEmoteTests(unittest.TestCase):
    def setUp(self):
        _CACHE.clear()
        self.addCleanup(_CACHE.clear)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)

    def test_official_catalogue_types_and_size_are_validated(self):
        catalog = parse_catalogue(payload())
        self.assertEqual(set(catalog), {"[doge]", "[热词系列_好耶]", "[热词系列_妙啊]"})
        self.assertEqual(catalog["[热词系列_好耶]"]["size"], 2)
        self.assertNotIn("url", str(catalog))
        for bad in ({"code":-101}, {"code":True, "data":{"packages":[]}}, {"code":0,"data":{"packages":[]}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_catalogue(bad)

    def test_catalogue_uses_exact_official_picker_route_and_caches_without_files(self):
        account = MagicMock()
        account._json.return_value = payload()
        @contextmanager
        def client(*args, **kwargs):
            yield account
        with patch("src.bilibili_emotes.direct_inbox_client", side_effect=client) as opened:
            catalog, status = native_catalogue(BINDING, self.home)
            self.assertEqual(native_catalogue(BINDING, self.home), (catalog,status))
        opened.assert_called_once()
        account._client.get.assert_called_once_with("https://api.bilibili.com/x/emote/user/panel/web",params={"business":"reply"})
        self.assertEqual(status, {"status":"loaded","small":1,"large":2})
        self.assertEqual(list(self.home.iterdir()), [])

    def test_optional_catalogue_failure_is_bounded_and_does_not_break_reply(self):
        with patch("src.bilibili_emotes.direct_inbox_client", side_effect=RuntimeError("private-error")) as opened:
            catalog, status = native_catalogue(BINDING,self.home)
            native_catalogue(BINDING,self.home)
        opened.assert_called_once()
        self.assertEqual(set(catalog), {"[脱单doge]"})
        self.assertEqual(status["status"], "fallback")
        self.assertNotIn("private-error", str(status))

    def test_account_or_home_changes_do_not_reuse_a_different_catalogue(self):
        with patch("src.bilibili_emotes.direct_inbox_client", side_effect=RuntimeError("offline")) as opened:
            native_catalogue(BINDING,self.home)
            native_catalogue(BilibiliBinding("aike","aike","303","202"),self.home)
            native_catalogue(BINDING,self.home/'other')
        self.assertEqual(opened.call_count,3)

    def test_reply_palette_is_small_prioritizes_owner_and_can_include_native_large_emotes(self):
        catalog = parse_catalogue(payload())
        catalog.update({f"[合成_{i}]":{"size":2,"label":str(i)} for i in range(50)})
        choices=reply_choices(catalog,"[合成_49] [not-in-catalogue]")
        self.assertEqual(next(iter(choices)),"[合成_49]")
        self.assertLessEqual(len(choices),18)
        self.assertIn("[热词系列_好耶]",choices)
        self.assertNotIn("[not-in-catalogue]",choices)


if __name__ == "__main__":
    unittest.main()
