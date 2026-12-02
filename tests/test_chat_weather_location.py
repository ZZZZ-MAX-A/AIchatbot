from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from pure_ai_chat_loader import AI_CHAT_ROOT, ensure_ai_chat_packages, load_module


class WeatherLocationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        ensure_ai_chat_packages()
        cls.module = load_module(
            "src.plugins.ai_chat.chat_weather_location", AI_CHAT_ROOT / "chat_weather_location.py",
        )

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "weather-location.json"
        self.config = SimpleNamespace(
            chat_weather_default_location="默认示例", chat_weather_default_latitude=30,
            chat_weather_default_longitude=120,
        )
        self.state = self.module.WeatherLocationState((
            self.module.WeatherLocation("示例甲", 28, 116, ("甲", "城市甲")),
            self.module.WeatherLocation("示例乙", 27, 114, ("乙", "城市乙")),
        ))

    def command(self, text):
        return self.module.weather_location_command(self.config, text, path=self.path)

    def test_missing_store_uses_config_default_and_status_does_not_write(self):
        location = self.module.resolve_weather_location(self.config, path=self.path)
        self.assertEqual(location.name, "默认示例")
        self.assertIn("默认示例", self.command(""))
        self.assertFalse(self.path.exists())

    def test_alias_switch_persists_and_default_can_be_restored(self):
        self.module.save_weather_locations(self.state, path=self.path)
        self.assertIn("示例甲", self.command(" 城 市 甲 "))
        # A fresh module instance also reads the saved selection after reload.
        reloaded = load_module("weather_location_reload_test", AI_CHAT_ROOT / "chat_weather_location.py")
        self.assertEqual(reloaded.resolve_weather_location(self.config, path=self.path).name, "示例甲")
        self.assertIn("示例乙", self.command("乙"))
        self.assertEqual(self.module.resolve_weather_location(self.config, path=self.path).longitude, 114)
        self.assertIn("默认示例", self.command("默认"))
        self.assertEqual(self.module.load_weather_locations(path=self.path).selected, "")
        self.assertEqual(list(self.path.parent.glob("*.tmp")), [])

    def test_unknown_location_or_status_does_not_change_selection(self):
        state = self.module.WeatherLocationState(self.state.locations, "示例甲")
        self.module.save_weather_locations(state, path=self.path)
        original = self.path.read_bytes()
        self.assertIn("没有这个预设地点", self.command("未知地点"))
        self.assertIn("当前天气地点：示例甲", self.command("列表"))
        self.assertEqual(self.path.read_bytes(), original)

    def test_corrupt_or_ambiguous_settings_fail_without_overwriting(self):
        valid = {"version": 1, "selected": "示例甲", "locations": [
            {"name": "示例甲", "latitude": 28, "longitude": 116, "aliases": ["甲"]},
        ]}
        invalid = ["{", json.dumps({**valid, "selected": "不存在"}), json.dumps({
            **valid, "locations": valid["locations"] + [
                {"name": "示例乙", "latitude": 27, "longitude": 114, "aliases": ["甲"]},
            ],
        })]
        for raw in invalid:
            with self.subTest(raw=raw):
                self.path.write_text(raw, encoding="utf-8")
                with self.assertRaises(self.module.WeatherLocationError):
                    self.command("甲")
                self.assertEqual(self.path.read_text(encoding="utf-8"), raw)

    def test_invalid_coordinates_cannot_be_saved(self):
        for value in (True, 91, float("nan")):
            with self.subTest(value=value), self.assertRaises(self.module.WeatherLocationError):
                self.module.save_weather_locations(self.module.WeatherLocationState((
                    self.module.WeatherLocation("示例甲", value, 116),
                )), path=self.path)
        self.assertFalse(self.path.exists())

    def test_command_rejects_non_owner_or_group_before_reading_settings(self):
        source = (AI_CHAT_ROOT / "__init__.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                    and node.name == "handle_weather_location")
        node.decorator_list = []
        event_type = type("PrivateEvent", (), {})
        operation = Mock(return_value="saved")

        class Finished(Exception):
            pass

        class Matcher:
            async def finish(self, text):
                self.reply = text
                raise Finished()

        namespace = {
            "MessageEvent": event_type, "PrivateMessageEvent": event_type, "Matcher": Matcher,
            "CommandArg": lambda: None, "config": self.config,
            "is_owner": lambda cfg, event: getattr(event, "owner", False),
            "asyncio": asyncio, "weather_location_command": operation,
            "WeatherLocationError": self.module.WeatherLocationError,
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<weather-command>", "exec"), namespace)
        visitor = event_type()
        owner = event_type()
        owner.owner = True
        argument = SimpleNamespace(extract_plain_text=lambda: "甲")
        for event in (object(), visitor):
            matcher = Matcher()
            with self.assertRaises(Finished):
                asyncio.run(namespace["handle_weather_location"](event, matcher, argument))
            self.assertIn("只能由主人在私聊", matcher.reply)
        operation.assert_not_called()
        matcher = Matcher()
        with self.assertRaises(Finished):
            asyncio.run(namespace["handle_weather_location"](owner, matcher, argument))
        operation.assert_called_once_with(self.config, "甲")
        self.assertEqual(matcher.reply, "saved")


if __name__ == "__main__":
    unittest.main()
