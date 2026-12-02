from __future__ import annotations

import ast
import asyncio
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

import httpx

from pure_ai_chat_loader import AI_CHAT_ROOT, load_chat_weather_module, load_module


class ChatWeatherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.weather = load_chat_weather_module()
        cls.today = date(2026, 7, 31)

    def setUp(self) -> None:
        self.weather.clear_weather_cache()

    def test_explicit_weather_requires_no_classifier(self):
        intent = self.weather.detect_weather_intent(
            "爱可，萍乡明天会下雨吗？",
            mode="owner_explicit",
            today=self.today,
        )

        self.assertIsNotNone(intent)
        self.assertEqual(intent.kind.value, "explicit")
        self.assertEqual(intent.target_date, date(2026, 8, 1))

    def test_owner_auto_matches_near_future_outing(self):
        intent = self.weather.detect_weather_intent(
            "明天想出去逛逛",
            mode="owner_auto",
            today=self.today,
        )

        self.assertIsNotNone(intent)
        self.assertEqual(intent.kind.value, "implicit_outing")
        self.assertEqual(intent.target_date, date(2026, 8, 1))

    def test_tomorrow_uses_beijing_three_am_boundary(self):
        examples = (
            ("2026-11-09T23:59:59+08:00", date(2026, 11, 10), False),
            ("2026-11-10T00:00:00+08:00", date(2026, 11, 10), True),
            ("2026-11-10T02:59:59+08:00", date(2026, 11, 10), True),
            ("2026-11-10T03:00:00+08:00", date(2026, 11, 11), False),
            ("2026-11-10T18:00:00+08:00", date(2026, 11, 11), False),
            ("2026-11-09T18:59:59+00:00", date(2026, 11, 10), True),
            ("2026-12-31T02:00:00+08:00", date(2026, 12, 31), True),
            ("2026-12-31T03:00:00+08:00", date(2027, 1, 1), False),
        )
        for snapshot, target_date, adjusted in examples:
            for text in ("明天天气怎么样？", "明日气温多少？"):
                with self.subTest(snapshot=snapshot, text=text):
                    intent = self.weather.detect_weather_intent(
                        text, mode="owner_explicit", now=datetime.fromisoformat(snapshot),
                    )
                    self.assertIsNotNone(intent)
                    self.assertEqual(intent.target_date, target_date)
                    self.assertEqual(intent.day_offset, 0 if adjusted else 1)
                    self.assertEqual(intent.tomorrow_means_today, adjusted)

    def test_today_and_day_after_tomorrow_keep_calendar_meaning_before_three_am(self):
        now = datetime.fromisoformat("2026-11-10T02:00:00+08:00")
        for text, target in (("今天天气怎么样？", date(2026, 11, 10)),
                             ("后天天气怎么样？", date(2026, 11, 12))):
            with self.subTest(text=text):
                intent = self.weather.detect_weather_intent(text, mode="owner_auto", now=now)
                self.assertEqual(intent.target_date, target)
                self.assertFalse(intent.tomorrow_means_today)

    def test_explicit_only_does_not_match_implicit_outing(self):
        intent = self.weather.detect_weather_intent(
            "明天想出去逛逛",
            mode="owner_explicit",
            today=self.today,
        )

        self.assertIsNone(intent)

    def test_ambiguous_temperature_word_does_not_trigger_weather(self):
        examples = (
            "感受你的温度",
            "（你慢慢靠近爱可，让她感受你的温度，随后轻抚她的手臂）",
            "你靠近时那点温度让我安心",
            "室内温度有点高",
            "这个角度是几度？",
            "水温多少度？",
        )

        for text in examples:
            with self.subTest(text=text):
                self.assertIsNone(
                    self.weather.detect_weather_intent(
                        text,
                        mode="owner_auto",
                        today=self.today,
                    )
                )

    def test_direct_temperature_questions_still_trigger_weather(self):
        examples = (
            "明天气温多少？",
            "现在多少度？",
            "今天温度怎么样？",
            "外面温度是多少？",
            "明天会下雨？",
            "要带伞吗？",
            "天气",
            "明天天气",
        )

        for text in examples:
            with self.subTest(text=text):
                intent = self.weather.detect_weather_intent(
                    text,
                    mode="owner_auto",
                    today=self.today,
                )
                self.assertIsNotNone(intent)
                self.assertEqual(intent.kind.value, "explicit")

    def test_weather_statement_does_not_require_a_weather_answer(self):
        for text in (
            "今天下雨了，我想陪你聊天",
            "感受你的温度，今天风大",
            "今天下雨了，我想陪你聊天，可以吗？",
            "今天下雨了。你想干什么？",
        ):
            with self.subTest(text=text):
                intent = self.weather.detect_weather_intent(
                    text, mode="owner_auto", today=self.today,
                )
                self.assertIsNotNone(intent)
                self.assertEqual(intent.kind.value, "implicit_weather")
                self.assertIsNone(self.weather.detect_weather_intent(text, mode="owner_explicit"))

    def test_router_excludes_writing_translation_hypothetical_and_past(self):
        examples = (
            "帮我写一篇明天出去逛逛的故事",
            "把明天会下雨吗翻译成英语",
            "假设明天下雨应该怎么写",
            "昨天天气怎么样",
        )

        for text in examples:
            with self.subTest(text=text):
                self.assertIsNone(
                    self.weather.detect_weather_intent(
                        text,
                        mode="owner_auto",
                        today=self.today,
                    )
                )

    def payload(self, target_date: date | None = None):
        selected_date = target_date or self.today
        return {
            "timezone": "Asia/Shanghai",
            "daily": {
                "time": [selected_date.isoformat()],
                "weather_code": [61],
                "temperature_2m_max": [33.2],
                "temperature_2m_min": [26.4],
                "precipitation_probability_max": [70],
                "wind_speed_10m_max": [15.3],
            },
        }

    def test_structured_response_is_validated_and_formatted(self):
        fetched_at = datetime(
            2026,
            7,
            31,
            12,
            0,
            tzinfo=timezone(timedelta(hours=8)),
        )
        forecast = self.weather.parse_open_meteo_forecast(
            self.payload(),
            location="萍乡",
            target_date=self.today,
            fetched_at=fetched_at,
        )
        context = self.weather.build_weather_system_context(
            forecast, answer_requested=True, reference_date=self.today,
        )

        self.assertEqual(forecast.condition, "有雨")
        self.assertIn("地点：萍乡", context)
        self.assertIn("最大降水概率：70%", context)
        self.assertIn("萍乡今天", context)
        self.assertIn("不要向用户展示 YYYY-MM-DD", context)
        self.assertIn("只供本轮回答使用", context)
        self.assertNotIn("http", context)
        self.assertIn("来源：Open-Meteo", context)

    def test_current_conditions_are_included_for_today(self):
        fetched_at = datetime(2026, 7, 31, 12, 0, tzinfo=timezone(timedelta(hours=8)))
        payload = self.payload()
        payload["current"] = {
            "time": "2026-07-31T12:00",
            "temperature_2m": 31.4,
            "weather_code": 0,
            "is_day": 1,
        }
        forecast = self.weather.parse_open_meteo_forecast(
            payload,
            location="萍乡",
            target_date=self.today,
            fetched_at=fetched_at,
        )

        context = self.weather.build_weather_system_context(
            forecast,
            answer_requested=True,
            reference_date=self.today,
        )

        self.assertEqual(forecast.current_condition, "晴")
        self.assertIn("此刻实况：晴，31.4℃", context)
        self.assertIn("全天最显著天气为有雨", context)

    def test_background_weather_leaves_reminder_to_context_and_value(self):
        forecast = self.weather.parse_open_meteo_forecast(
            self.payload(),
            location="萍乡",
            target_date=self.today,
        )

        context = self.weather.build_weather_system_context(
            forecast,
            answer_requested=False,
        )

        self.assertIn("结合当前情景和实际提醒价值", context)
        self.assertIn("天气平稳或与当前情景无关时可以不提", context)
        self.assertIn("不要生硬转移话题或重复已有提醒", context)
        self.assertNotIn("仅当", context)
        self.assertNotIn("睡前", context)
        self.assertNotIn("清晨", context)
        self.assertNotIn("用户本轮明确询问天气", context)
        self.assertNotIn("回复中应至少一次明确地点", context)

    def test_background_has_two_compact_days_with_one_source(self):
        fetched_at = datetime(2026, 7, 31, 23, 59, tzinfo=self.weather.CHINA_STANDARD_TIME)
        forecasts = tuple(self.weather.parse_open_meteo_forecast(
            self.payload(self.today + timedelta(days=offset)),
            location="测试地点", target_date=self.today + timedelta(days=offset), fetched_at=fetched_at,
        ) for offset in (0, 1))
        context = self.weather.build_weather_system_context(
            forecasts[0], related_forecasts=forecasts[1:], reference_date=self.today,
        )
        self.assertIn("今天(2026-07-31)", context)
        self.assertIn("明天(2026-08-01)", context)
        self.assertEqual(context.count("来源："), 1)
        self.assertLess(len(context), 700)
        # A cached next-day forecast becomes today's after Beijing midnight.
        context = self.weather.build_weather_system_context(
            forecasts[1], reference_date=self.today + timedelta(days=1),
        )
        self.assertIn("今天(2026-08-01)", context)
        self.assertNotIn("明天(2026-08-01)", context)

    def test_batch_fetch_gets_two_validated_days_in_one_request(self):
        today = datetime.now(self.weather.CHINA_STANDARD_TIME).date()
        targets = (today, today + timedelta(days=1))
        payloads = [self.payload(target) for target in targets]
        payload = {"timezone": "Asia/Shanghai", "daily": {
            field: [item["daily"][field][0] for item in payloads]
            for field in payloads[0]["daily"]
        }}
        requests = []

        def handler(request):
            requests.append(request)
            return httpx.Response(200, json=payload)

        async def run():
            async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
                return await self.weather.fetch_open_meteo_forecasts(
                    latitude=27.62, longitude=113.85, location="测试地点",
                    target_dates=targets, timeout_seconds=3, client=client,
                )

        forecasts = asyncio.run(run())
        self.assertEqual(len(requests), 1)
        self.assertEqual(tuple(item.forecast_date for item in forecasts), targets)

    def test_failed_fetch_backoff_expires_and_is_location_scoped(self):
        location = dict(location="测试地点", latitude=27.62, longitude=113.85)
        self.weather.remember_weather_failure(**location, clock=lambda: 100)
        self.assertTrue(self.weather.weather_fetch_in_backoff(**location, clock=lambda: 159))
        self.assertFalse(self.weather.weather_fetch_in_backoff(**location, clock=lambda: 160))
        self.assertFalse(self.weather.weather_fetch_in_backoff(
            **{**location, "latitude": 27.63}, clock=lambda: 110,
        ))

    def test_response_rejects_wrong_timezone_and_invalid_probability(self):
        wrong_timezone = self.payload()
        wrong_timezone["timezone"] = "UTC"
        with self.assertRaisesRegex(ValueError, "timezone"):
            self.weather.parse_open_meteo_forecast(
                wrong_timezone,
                location="萍乡",
                target_date=self.today,
            )

        invalid_probability = self.payload()
        invalid_probability["daily"]["precipitation_probability_max"] = [101]
        with self.assertRaisesRegex(ValueError, "precipitation_probability_max"):
            self.weather.parse_open_meteo_forecast(
                invalid_probability,
                location="萍乡",
                target_date=self.today,
            )

    def test_fetch_makes_one_bounded_request_without_retry(self):
        target_date = datetime.now(self.weather.CHINA_STANDARD_TIME).date()
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json=self.payload(target_date),
            )

        async def run():
            transport = httpx.MockTransport(handler)
            async with httpx.AsyncClient(transport=transport) as client:
                return await self.weather.fetch_open_meteo_forecast(
                    latitude=27.62,
                    longitude=113.85,
                    location="萍乡",
                    target_date=target_date,
                    timeout_seconds=3,
                    client=client,
                )

        forecast = asyncio.run(run())

        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0].url.host, "api.open-meteo.com")
        self.assertEqual(forecast.location, "萍乡")

    def test_unavailable_context_forbids_weather_guessing(self):
        context = self.weather.build_weather_unavailable_system_context()

        self.assertIn("不得根据模型记忆猜测", context)
        self.assertNotIn("MainAgent", context)
        self.assertNotIn("Tavily", context)

    def test_validated_forecast_cache_is_short_lived_and_bounded(self):
        fetched_at = datetime(
            2026,
            7,
            31,
            12,
            0,
            tzinfo=timezone(timedelta(hours=8)),
        )
        forecast = self.weather.parse_open_meteo_forecast(
            self.payload(),
            location="萍乡",
            target_date=self.today,
            fetched_at=fetched_at,
        )
        self.weather.remember_weather_forecast(
            forecast,
            latitude=27.62,
            longitude=113.85,
            clock=lambda: 100.0,
        )

        cached = self.weather.cached_weather_forecast(
            location="萍乡",
            latitude=27.62,
            longitude=113.85,
            target_date=self.today,
            clock=lambda: 101.0,
        )
        expired = self.weather.cached_weather_forecast(
            location="萍乡",
            latitude=27.62,
            longitude=113.85,
            target_date=self.today,
            clock=lambda: 701.0,
        )

        self.assertEqual(cached, forecast)
        self.assertIsNone(expired)


class ChatWeatherIntegrationContractTests(unittest.TestCase):
    def setUp(self):
        weather = load_chat_weather_module()
        weather.clear_weather_cache()
        self.addCleanup(weather.clear_weather_cache)
        self.weather = weather
        self.location_module = load_module(
            "src.plugins.ai_chat.chat_weather_location", AI_CHAT_ROOT / "chat_weather_location.py",
        )
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.location_path = Path(temporary.name) / "weather-location.json"
        self.now = datetime(2026, 11, 10, 23, 50, tzinfo=weather.CHINA_STANDARD_TIME)
        source = Path(weather.__file__).with_name("__init__.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        node = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef)
                    and node.name == "build_chat_weather_context")
        event_type = type("PrivateEvent", (), {})
        config = SimpleNamespace(
            enable_chat_weather=True, chat_weather_mode="owner_auto",
            chat_weather_provider="open_meteo", chat_weather_default_location="测试地点",
            chat_weather_default_latitude=27.62, chat_weather_default_longitude=113.85,
            chat_weather_timeout_seconds=5,
        )
        async def provider(**kwargs):
            return tuple(weather.WeatherForecast(
                location=kwargs["location"], forecast_date=target,
                weather_code=0, condition="晴", temperature_min_c=15, temperature_max_c=23,
                precipitation_probability_percent=0, wind_speed_max_kmh=5, fetched_at=self.now,
            ) for target in kwargs["target_dates"])

        build_context = Mock(wraps=weather.build_weather_system_context)
        fetch = AsyncMock(side_effect=provider)
        namespace = {
            "MessageEvent": event_type, "PrivateMessageEvent": event_type,
            "datetime": datetime, "timedelta": timedelta, "CHINA_STANDARD_TIME": weather.CHINA_STANDARD_TIME,
            "config": config, "is_owner": lambda *args: True,
            "resolve_weather_location": lambda cfg: self.location_module.resolve_weather_location(
                cfg, path=self.location_path,
            ),
            "WeatherLocationError": self.location_module.WeatherLocationError,
            "ChatWeatherMode": weather.ChatWeatherMode, "WeatherIntentKind": weather.WeatherIntentKind,
            "normalize_chat_weather_mode": weather.normalize_chat_weather_mode,
            "detect_weather_intent": weather.detect_weather_intent,
            "shadow_weather_intent": weather.shadow_weather_intent,
            "cached_weather_forecast": weather.cached_weather_forecast,
            "fetch_open_meteo_forecasts": fetch, "remember_weather_forecast": weather.remember_weather_forecast,
            "weather_fetch_in_backoff": weather.weather_fetch_in_backoff,
            "remember_weather_failure": weather.remember_weather_failure,
            "build_weather_system_context": build_context,
            "build_weather_unavailable_system_context": weather.build_weather_unavailable_system_context,
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), "<weather-runtime>", "exec"), namespace)
        self.namespace = namespace
        self.run = lambda text, **kwargs: asyncio.run(namespace["build_chat_weather_context"](
            kwargs.pop("event", event_type()), text, now=kwargs.pop("now", self.now), **kwargs,
        ))
        self.config = config
        self.fetch = fetch
        self.build_context = build_context

    def test_auto_background_is_present_without_keywords_and_cache_is_reused(self):
        for text in ("你好", "感受你的温度", "晚安", "我准备去工作了", "给我讲个故事"):
            with self.subTest(text=text):
                context = self.run(text)
                self.assertIn("今天(2026-11-10)", context)
                self.assertIn("明天(2026-11-11)", context)
                self.assertIn("天气平稳或与当前情景无关时可以不提", context)
                self.assertFalse(self.build_context.call_args.kwargs["answer_requested"])
        self.fetch.assert_awaited_once()
        self.assertEqual(self.fetch.call_args.kwargs["target_dates"],
                         (self.now.date(), self.now.date() + timedelta(days=1)))

    def test_runtime_only_requests_weather_answers_for_direct_questions(self):
        for text, requested in (("明天气温多少？", True), ("明天想出去逛逛", False),
                                ("今天下雨了，我想陪你聊天", False), ("感受你的温度", False)):
            with self.subTest(text=text):
                self.assertIn("[本轮天气背景]", self.run(text))
                self.assertEqual(self.build_context.call_args.kwargs["answer_requested"], requested)

    def test_switch_location_replaces_background_coordinates_and_keeps_cache_separate(self):
        location = self.location_module
        state = location.WeatherLocationState((
            location.WeatherLocation("示例甲", 28, 116, ("甲",)),
            location.WeatherLocation("示例乙", 27, 114, ("乙",)),
        ), "示例甲")
        location.save_weather_locations(state, path=self.location_path)
        self.assertIn("地点：示例甲", self.run("你好"))
        self.assertEqual(self.fetch.call_args.kwargs["latitude"], 28)
        location.weather_location_command(self.config, "乙", path=self.location_path)
        self.assertIn("地点：示例乙", self.run("你好"))
        self.assertEqual(self.fetch.call_args.kwargs["latitude"], 27)
        self.assertEqual(self.fetch.call_args.kwargs["longitude"], 114)
        location.weather_location_command(self.config, "甲", path=self.location_path)
        self.assertIn("地点：示例甲", self.run("你好"))
        self.assertEqual(self.fetch.await_count, 2)

    def test_corrupt_location_store_does_not_silently_use_old_default(self):
        self.location_path.write_text("{", encoding="utf-8")
        self.assertIn("预报暂不可用", self.run("你好"))
        self.fetch.assert_not_awaited()

    def test_background_failure_is_silent_and_backs_off(self):
        self.fetch.side_effect = RuntimeError("provider unavailable")
        for text in ("你好", "晚安"):
            self.assertIn("无需主动提及获取失败", self.run(text))
        self.fetch.assert_awaited_once()
        self.assertIn("不得根据模型记忆猜测", self.run("明天天气怎么样？"))
        self.fetch.assert_awaited_once()

    def test_location_prompt_is_only_used_for_direct_question(self):
        self.config.chat_weather_default_location = ""
        self.assertIn("无需主动提及获取失败", self.run("你好"))
        self.assertIn("询问主人当前所在城市", self.run("明天天气怎么样？"))
        self.fetch.assert_not_awaited()

    def test_explicit_mode_and_disabled_or_unauthorized_modes_do_not_fetch_background(self):
        self.config.chat_weather_mode = "owner_explicit"
        self.assertEqual(self.run("晚安"), "")
        self.assertIn("用户本轮明确询问天气", self.run("明天天气怎么样？"))
        self.assertEqual(len(self.fetch.call_args.kwargs["target_dates"]), 1)
        self.fetch.reset_mock()
        for mode in ("off", "shadow"):
            self.config.chat_weather_mode = mode
            self.assertEqual(self.run("明天天气怎么样？"), "")
        self.config.chat_weather_mode = "owner_auto"
        self.assertEqual(self.run("你好", event=object()), "")
        self.namespace["is_owner"] = lambda *args: False
        self.assertEqual(self.run("你好"), "")
        self.namespace["is_owner"] = lambda *args: True
        self.config.enable_chat_weather = False
        self.assertEqual(self.run("你好"), "")
        self.fetch.assert_not_awaited()

    def test_midnight_refresh_fetches_missing_date_and_relabels_cached_forecast(self):
        self.run("晚安")
        tomorrow = self.now + timedelta(hours=1)
        context = self.run("你好", now=tomorrow)
        self.assertIn("今天(2026-11-11)", context)
        self.assertIn("明天(2026-11-12)", context)
        self.assertEqual(self.fetch.call_args.kwargs["target_dates"], (date(2026, 11, 12),))

    def test_early_tomorrow_question_selects_today_without_relabeling_two_day_background(self):
        for hour, target, label in ((0, date(2026, 11, 10), "今天"),
                                    (2, date(2026, 11, 10), "今天"),
                                    (3, date(2026, 11, 11), "明天")):
            with self.subTest(hour=hour):
                now = self.now.replace(hour=hour, minute=0)
                context = self.run("明天天气怎么样？", now=now)
                self.assertIn("今天(2026-11-10)", context)
                self.assertIn("明天(2026-11-11)", context)
                self.assertEqual(self.build_context.call_args.args[0].forecast_date, target)
                self.assertIn(f"本轮应回答的预报：测试地点{label}（{target.isoformat()}）", context)
                self.assertEqual("作息习惯指今天" in context, hour < 3)
        # Both days are cached; crossing 03:00 changes selection, not the data.
        self.fetch.assert_awaited_once()

    def test_explicit_mode_also_fetches_today_for_early_tomorrow_question(self):
        self.config.chat_weather_mode = "owner_explicit"
        self.run("明天天气怎么样？", now=self.now.replace(hour=2))
        self.assertEqual(self.fetch.call_args.kwargs["target_dates"], (date(2026, 11, 10),))

    def test_early_morning_background_still_contains_two_calendar_days_without_forcing_reply(self):
        context = self.run("晚安", now=self.now.replace(hour=1))
        self.assertIn("今天(2026-11-10)", context)
        self.assertIn("明天(2026-11-11)", context)
        self.assertFalse(self.build_context.call_args.kwargs["answer_requested"])
        self.assertNotIn("本轮应回答的预报", context)

    def test_explicit_day_after_tomorrow_is_included_with_background(self):
        context = self.run("后天天气怎么样？")
        self.assertIn("后天(2026-11-12)", context)
        self.assertIn("测试地点后天", context)
        self.fetch.assert_awaited_once()

    def test_weather_is_ephemeral_owner_private_chat_capability(self):
        plugin = Path(load_chat_weather_module().__file__)
        source = plugin.read_text(encoding="utf-8")
        runtime_source = plugin.with_name("__init__.py").read_text(encoding="utf-8")

        self.assertIn("OPEN_METEO_FORECAST_URL", source)
        self.assertNotIn("main_agent", source.lower())
        self.assertNotIn("tavily", source.lower())
        weather_start = runtime_source.index("async def build_chat_weather_context(")
        weather_end = runtime_source.index(
            "def combine_ephemeral_chat_system_contexts(",
            weather_start,
        )
        weather_block = runtime_source[weather_start:weather_end]
        self.assertIn("isinstance(event, PrivateMessageEvent)", weather_block)
        self.assertIn("is_owner(config, event)", weather_block)
        self.assertIn("except Exception", weather_block)
        self.assertIn("return build_weather_unavailable_system_context()", weather_block)


if __name__ == "__main__":
    unittest.main()
