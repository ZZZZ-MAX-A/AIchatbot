from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from enum import Enum
import math
import re
from time import monotonic
from typing import Any

import httpx


OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
CHAT_WEATHER_TIMEZONE = "Asia/Shanghai"
CHINA_STANDARD_TIME = timezone(timedelta(hours=8), name=CHAT_WEATHER_TIMEZONE)
MAX_WEATHER_RESPONSE_BYTES = 65_536
WEATHER_CACHE_TTL_SECONDS = 600
WEATHER_FAILURE_BACKOFF_SECONDS = 60
WEATHER_DAY_ROLLOVER_HOUR = 3
MAX_WEATHER_CACHE_ENTRIES = 8


_weather_cache: dict[
    tuple[str, float, float, date],
    tuple[float, "WeatherForecast"],
] = {}
_weather_retry_after: dict[tuple[str, float, float], float] = {}


class ChatWeatherMode(str, Enum):
    OFF = "off"
    SHADOW = "shadow"
    OWNER_EXPLICIT = "owner_explicit"
    OWNER_AUTO = "owner_auto"


class WeatherIntentKind(str, Enum):
    EXPLICIT = "explicit"
    IMPLICIT_WEATHER = "implicit_weather"
    IMPLICIT_OUTING = "implicit_outing"


@dataclass(frozen=True)
class WeatherIntent:
    kind: WeatherIntentKind
    target_date: date
    day_offset: int
    tomorrow_means_today: bool = False


@dataclass(frozen=True)
class WeatherForecast:
    location: str
    forecast_date: date
    weather_code: int
    condition: str
    temperature_min_c: float
    temperature_max_c: float
    precipitation_probability_percent: int
    wind_speed_max_kmh: float
    fetched_at: datetime
    current_temperature_c: float | None = None
    current_condition: str | None = None
    current_is_day: bool | None = None


def _weather_cache_key(
    *,
    location: str,
    latitude: float,
    longitude: float,
    target_date: date,
) -> tuple[str, float, float, date]:
    return (
        location.strip(),
        round(float(latitude), 4),
        round(float(longitude), 4),
        target_date,
    )


def cached_weather_forecast(
    *,
    location: str,
    latitude: float,
    longitude: float,
    target_date: date,
    clock=monotonic,
) -> WeatherForecast | None:
    now = float(clock())
    expired = [
        key
        for key, (expires_at, _) in _weather_cache.items()
        if expires_at <= now
    ]
    for key in expired:
        _weather_cache.pop(key, None)
    entry = _weather_cache.get(
        _weather_cache_key(
            location=location,
            latitude=latitude,
            longitude=longitude,
            target_date=target_date,
        )
    )
    return entry[1] if entry is not None else None


def remember_weather_forecast(
    forecast: WeatherForecast,
    *,
    latitude: float,
    longitude: float,
    clock=monotonic,
) -> None:
    key = _weather_cache_key(
        location=forecast.location,
        latitude=latitude,
        longitude=longitude,
        target_date=forecast.forecast_date,
    )
    if len(_weather_cache) >= MAX_WEATHER_CACHE_ENTRIES and key not in _weather_cache:
        oldest_key = min(_weather_cache, key=lambda item: _weather_cache[item][0])
        _weather_cache.pop(oldest_key, None)
    _weather_cache[key] = (
        float(clock()) + WEATHER_CACHE_TTL_SECONDS,
        forecast,
    )


def clear_weather_cache() -> None:
    _weather_cache.clear()
    _weather_retry_after.clear()


def weather_fetch_in_backoff(
    *, location: str, latitude: float, longitude: float, clock=monotonic,
) -> bool:
    key = (location.strip(), round(latitude, 4), round(longitude, 4))
    return _weather_retry_after.get(key, 0) > float(clock())


def remember_weather_failure(
    *, location: str, latitude: float, longitude: float, clock=monotonic,
) -> None:
    key = (location.strip(), round(latitude, 4), round(longitude, 4))
    if len(_weather_retry_after) >= MAX_WEATHER_CACHE_ENTRIES:
        oldest_key = min(_weather_retry_after, key=_weather_retry_after.get)
        _weather_retry_after.pop(oldest_key, None)
    _weather_retry_after[key] = float(clock()) + WEATHER_FAILURE_BACKOFF_SECONDS


_WRITING_OR_HYPOTHETICAL_MARKERS = (
    "写一篇",
    "写一个",
    "写个",
    "写成",
    "改写",
    "润色",
    "翻译",
    "造句",
    "故事",
    "小说",
    "文案",
    "歌词",
    "台词",
    "角色扮演",
    "假设",
    "假如",
    "如果故事里",
    "举例",
)
_WEATHER_MARKERS = (
    "天气",
    "气温",
    "下雨",
    "降雨",
    "有雨",
    "带伞",
    "刮风",
    "风大",
    "风力",
    "降温",
    "升温",
    "紫外线",
    "晒不晒",
)
_WEATHER_QUESTION_MARKERS = (
    "？", "?",
    "吗", "么", "如何", "怎么样", "怎样", "咋样", "多少", "几度",
    "什么", "会不会", "要不要", "需不需要", "用不用", "好不好",
    "大不大", "高不高", "低不低", "查", "预报", "告诉我", "报一下",
)
# Temperature alone also describes bodies, objects and emotions. Require an
# outdoor/time frame immediately before a temperature question instead.
_AMBIENT_TEMPERATURE_QUESTION = re.compile(
    r"(?:今天|明天|后天|今日|明日|现在|室外|外面|外边|外头)"
    r"(?:的)?(?:温度(?:是|有|大概|大约|会有|会)?(?:多少(?:度)?|几度|怎么样|如何|高不高)"
    r"|(?:是|有|大概|大约|会有|会)?(?:多少度|几度))"
)
_OUTING_MARKERS = (
    "出门",
    "出去",
    "逛逛",
    "逛街",
    "散步",
    "爬山",
    "骑行",
    "露营",
    "郊游",
    "旅游",
    "徒步",
    "野餐",
    "晒被子",
    "洗车",
)
_PAST_MARKERS = ("昨天", "前天", "上周", "以前", "那天")
_DAY_OFFSETS = (
    (("后天",), 2),
    (("明天", "明日"), 1),
    (("今天", "今日", "今晚", "今早", "今晨"), 0),
)


def normalize_chat_weather_mode(value: str) -> ChatWeatherMode:
    try:
        return ChatWeatherMode(value.strip().lower())
    except (AttributeError, ValueError):
        return ChatWeatherMode.OFF


def _day_offset_from_text(text: str) -> int | None:
    for markers, offset in _DAY_OFFSETS:
        if any(marker in text for marker in markers):
            return offset
    return None


def _is_weather_question(text: str) -> bool:
    # A question about another topic must not turn a weather statement in a
    # previous clause into an instruction to answer with a forecast.
    for clause in re.split(r"[，,。.!！;；]|(?<=[?？])", text):
        if (
            any(marker in clause for marker in _WEATHER_MARKERS)
            and any(marker in clause for marker in _WEATHER_QUESTION_MARKERS)
        ):
            return True
        if re.fullmatch(
            r"(?:(?:今天|明天|后天|今日|明日|今晚)的?)?(?:天气|气温|天气预报)[？?]?",
            clause,
        ) or _AMBIENT_TEMPERATURE_QUESTION.search(clause):
            return True
    return False


def detect_weather_intent(
    text: str,
    *,
    mode: str | ChatWeatherMode,
    today: date | None = None,
    now: datetime | None = None,
) -> WeatherIntent | None:
    selected_mode = (
        mode if isinstance(mode, ChatWeatherMode) else normalize_chat_weather_mode(mode)
    )
    if selected_mode in {ChatWeatherMode.OFF, ChatWeatherMode.SHADOW}:
        return None
    if not isinstance(text, str):
        return None
    compact = re.sub(r"\s+", "", text).strip()
    if not compact or len(compact) > 240:
        return None
    if any(marker in compact for marker in _WRITING_OR_HYPOTHETICAL_MARKERS):
        return None
    if any(marker in compact for marker in _PAST_MARKERS):
        return None

    # Date-only callers have no time-of-day information; retain their calendar
    # semantics. Runtime callers pass the same aware snapshot as the chat clock.
    if now is not None:
        local_now = now.astimezone(CHINA_STANDARD_TIME)
    elif today is not None:
        local_now = datetime(today.year, today.month, today.day, 12, tzinfo=CHINA_STANDARD_TIME)
    else:
        local_now = datetime.now(CHINA_STANDARD_TIME)
    base_date = local_now.date()
    day_offset = _day_offset_from_text(compact)
    tomorrow_means_today = day_offset == 1 and local_now.hour < WEATHER_DAY_ROLLOVER_HOUR
    if tomorrow_means_today:
        day_offset = 0
    mentions_weather = any(marker in compact for marker in _WEATHER_MARKERS)
    if _is_weather_question(compact):
        offset = 0 if day_offset is None else day_offset
        return WeatherIntent(
            kind=WeatherIntentKind.EXPLICIT,
            target_date=base_date + timedelta(days=offset),
            day_offset=offset,
            tomorrow_means_today=tomorrow_means_today,
        )

    if selected_mode != ChatWeatherMode.OWNER_AUTO:
        return None
    if mentions_weather:
        offset = 0 if day_offset is None else day_offset
        return WeatherIntent(
            kind=WeatherIntentKind.IMPLICIT_WEATHER,
            target_date=base_date + timedelta(days=offset),
            day_offset=offset,
            tomorrow_means_today=tomorrow_means_today,
        )
    if day_offset is None:
        return None
    if not any(marker in compact for marker in _OUTING_MARKERS):
        return None
    return WeatherIntent(
        kind=WeatherIntentKind.IMPLICIT_OUTING,
        target_date=base_date + timedelta(days=day_offset),
        day_offset=day_offset,
        tomorrow_means_today=tomorrow_means_today,
    )


def shadow_weather_intent(
    text: str,
    *,
    today: date | None = None,
    now: datetime | None = None,
) -> WeatherIntent | None:
    """Evaluate the auto policy without authorizing an external request."""
    return detect_weather_intent(
        text,
        mode=ChatWeatherMode.OWNER_AUTO,
        today=today,
        now=now,
    )


def _number(value: Any, *, field: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"invalid {field}")
    converted = float(value)
    if not math.isfinite(converted) or not minimum <= converted <= maximum:
        raise ValueError(f"invalid {field}")
    return converted


def _integer(value: Any, *, field: str, minimum: int, maximum: int) -> int:
    converted = _number(value, field=field, minimum=minimum, maximum=maximum)
    if not converted.is_integer():
        raise ValueError(f"invalid {field}")
    return int(converted)


def weather_condition_label(code: int) -> str:
    if code == 0:
        return "晴"
    if code in {1, 2}:
        return "晴间多云"
    if code == 3:
        return "阴"
    if code in {45, 48}:
        return "有雾"
    if 51 <= code <= 57:
        return "毛毛雨"
    if 61 <= code <= 67:
        return "有雨"
    if 71 <= code <= 77:
        return "有雪"
    if 80 <= code <= 82:
        return "阵雨"
    if 85 <= code <= 86:
        return "阵雪"
    if 95 <= code <= 99:
        return "雷暴"
    raise ValueError("unsupported weather code")


def parse_open_meteo_forecast(
    payload: Any,
    *,
    location: str,
    target_date: date,
    fetched_at: datetime | None = None,
) -> WeatherForecast:
    if not isinstance(payload, dict):
        raise ValueError("weather response must be an object")
    if payload.get("timezone") != CHAT_WEATHER_TIMEZONE:
        raise ValueError("unexpected weather timezone")
    daily = payload.get("daily")
    if not isinstance(daily, dict):
        raise ValueError("missing daily weather data")

    required_fields = (
        "time",
        "weather_code",
        "temperature_2m_max",
        "temperature_2m_min",
        "precipitation_probability_max",
        "wind_speed_10m_max",
    )
    values: dict[str, list[Any]] = {}
    for field in required_fields:
        candidate = daily.get(field)
        if not isinstance(candidate, list) or not 1 <= len(candidate) <= 16:
            raise ValueError(f"invalid daily field: {field}")
        values[field] = candidate
    expected_length = len(values["time"])
    if any(len(items) != expected_length for items in values.values()):
        raise ValueError("weather daily fields have inconsistent lengths")

    target_iso = target_date.isoformat()
    matches = [index for index, value in enumerate(values["time"]) if value == target_iso]
    if len(matches) != 1:
        raise ValueError("target forecast date is missing or duplicated")
    index = matches[0]

    code = _integer(
        values["weather_code"][index],
        field="weather_code",
        minimum=0,
        maximum=99,
    )
    minimum_temperature = _number(
        values["temperature_2m_min"][index],
        field="temperature_2m_min",
        minimum=-80,
        maximum=60,
    )
    maximum_temperature = _number(
        values["temperature_2m_max"][index],
        field="temperature_2m_max",
        minimum=-80,
        maximum=60,
    )
    if minimum_temperature > maximum_temperature:
        raise ValueError("weather temperature range is reversed")
    precipitation_probability = _integer(
        values["precipitation_probability_max"][index],
        field="precipitation_probability_max",
        minimum=0,
        maximum=100,
    )
    maximum_wind_speed = _number(
        values["wind_speed_10m_max"][index],
        field="wind_speed_10m_max",
        minimum=0,
        maximum=300,
    )
    observed = fetched_at or datetime.now(CHINA_STANDARD_TIME)
    if observed.tzinfo is None or observed.utcoffset() is None:
        raise ValueError("weather fetch time must be timezone-aware")

    current_temperature = None
    current_condition = None
    current_is_day = None
    current = payload.get("current")
    if (
        target_date == observed.astimezone(CHINA_STANDARD_TIME).date()
        and isinstance(current, dict)
    ):
        try:
            current_temperature = _number(
                current.get("temperature_2m"),
                field="current_temperature_2m",
                minimum=-80,
                maximum=60,
            )
            current_code = _integer(
                current.get("weather_code"),
                field="current_weather_code",
                minimum=0,
                maximum=99,
            )
            current_condition = weather_condition_label(current_code)
            raw_is_day = current.get("is_day")
            current_is_day = bool(raw_is_day) if isinstance(raw_is_day, int) else None
        except ValueError:
            current_temperature = None
            current_condition = None
            current_is_day = None

    return WeatherForecast(
        location=location.strip(),
        forecast_date=target_date,
        weather_code=code,
        condition=weather_condition_label(code),
        temperature_min_c=minimum_temperature,
        temperature_max_c=maximum_temperature,
        current_temperature_c=current_temperature,
        current_condition=current_condition,
        current_is_day=current_is_day,
        precipitation_probability_percent=precipitation_probability,
        wind_speed_max_kmh=maximum_wind_speed,
        fetched_at=observed.astimezone(CHINA_STANDARD_TIME),
    )


async def fetch_open_meteo_forecast(
    *,
    latitude: float,
    longitude: float,
    location: str,
    target_date: date,
    timeout_seconds: float,
    client: httpx.AsyncClient | None = None,
) -> WeatherForecast:
    forecasts = await fetch_open_meteo_forecasts(
        latitude=latitude, longitude=longitude, location=location,
        target_dates=(target_date,), timeout_seconds=timeout_seconds, client=client,
    )
    return forecasts[0]


async def fetch_open_meteo_forecasts(
    *,
    latitude: float,
    longitude: float,
    location: str,
    target_dates: tuple[date, ...],
    timeout_seconds: float,
    client: httpx.AsyncClient | None = None,
) -> tuple[WeatherForecast, ...]:
    latitude_value = _number(latitude, field="latitude", minimum=-90, maximum=90)
    longitude_value = _number(longitude, field="longitude", minimum=-180, maximum=180)
    timeout_value = _number(
        timeout_seconds,
        field="timeout_seconds",
        minimum=0.1,
        maximum=10,
    )
    today = datetime.now(CHINA_STANDARD_TIME).date()
    if not target_dates or any(not 0 <= (target - today).days <= 2 for target in target_dates):
        raise ValueError("weather target date is outside the supported window")

    params = {
        "latitude": latitude_value,
        "longitude": longitude_value,
        "daily": (
            "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max,wind_speed_10m_max"
        ),
        "current": "temperature_2m,weather_code,is_day",
        "timezone": CHAT_WEATHER_TIMEZONE,
        "forecast_days": 3,
        "temperature_unit": "celsius",
        "wind_speed_unit": "kmh",
    }
    owned_client = client is None
    selected_client = client or httpx.AsyncClient(
        timeout=httpx.Timeout(timeout_value),
        follow_redirects=False,
    )
    try:
        response = await selected_client.get(OPEN_METEO_FORECAST_URL, params=params)
        response.raise_for_status()
        if len(response.content) > MAX_WEATHER_RESPONSE_BYTES:
            raise ValueError("weather response is too large")
        content_type = response.headers.get("content-type", "").lower()
        if "application/json" not in content_type:
            raise ValueError("weather response is not JSON")
        payload = response.json()
        fetched_at = datetime.now(CHINA_STANDARD_TIME)
        return tuple(
            parse_open_meteo_forecast(
                payload, location=location, target_date=target_date, fetched_at=fetched_at,
            )
            for target_date in target_dates
        )
    finally:
        if owned_client:
            await selected_client.aclose()


def build_weather_system_context(
    forecast: WeatherForecast,
    *,
    answer_requested: bool = False,
    related_forecasts: tuple[WeatherForecast, ...] = (),
    reference_date: date | None = None,
    tomorrow_means_today: bool = False,
) -> str:
    today = reference_date or datetime.now(CHINA_STANDARD_TIME).date()
    day_offset = (forecast.forecast_date - today).days
    relative_date = {0: "今天", 1: "明天", 2: "后天"}.get(
        day_offset,
        "预报日期",
    )
    context = [
        "[本轮天气背景]",
        f"来源：Open-Meteo 日预报（已校验，缓存最多10分钟）；地点：{forecast.location}；日期按北京时间。",
    ]
    if forecast.current_condition is not None and forecast.current_temperature_c is not None:
        context.append(
            f"此刻实况：{forecast.current_condition}，{forecast.current_temperature_c:.1f}℃"
            f"（查询于 {forecast.fetched_at.strftime('%H:%M')}）。"
        )
    for item in sorted((forecast, *related_forecasts), key=lambda item: item.forecast_date):
        label = {0: "今天", 1: "明天", 2: "后天"}.get((item.forecast_date - today).days, "预报日期")
        context.append(
            f"{label}({item.forecast_date.isoformat()})：全天最显著天气为{item.condition}，"
            f"{item.temperature_min_c:.1f}～{item.temperature_max_c:.1f}℃，"
            f"最大降水概率：{item.precipitation_probability_percent}%，"
            f"最大风速：{item.wind_speed_max_kmh:.1f}km/h。"
        )
    context.extend((
        "只供本轮回答使用；日预报代表当天最显著的天气现象，可能是某个时段出现，不代表此刻或逐小时实况；不得补充未提供的事实或作绝对保证。",
        "结合当前情景和实际提醒价值，自行决定是否自然提取天气背景作简短关心或提醒；无需用户先问天气，也不限定使用场景。天气平稳或与当前情景无关时可以不提；不要生硬转移话题或重复已有提醒。",
        "如提及天气，地点及今天/明天/后天须对应预报；不要向用户展示 YYYY-MM-DD 日期、接口或查询过程；保持当前角色语气。",
    ))
    if tomorrow_means_today:
        context.append(
            "本轮用户所说的“明天/明日”按北京时间凌晨3点前的作息习惯指今天；使用今天这份预报，回复可自然说“你说的明天，也就是今天白天”。背景中的今天、明天仍按自然日标注。"
        )
    if answer_requested:
        context.extend(
            (
                "用户本轮明确询问天气；请保持当前角色卡语气，直接回答天气，并给出简短实用的建议。",
                f"本轮应回答的预报：{forecast.location}{relative_date}（{forecast.forecast_date.isoformat()}）。",
                f"回复中应至少一次明确地点和相对日期，例如“{forecast.location}{relative_date}”，让用户能直接确认预报对应哪里、哪一天。",
            )
        )
    return "\n".join(context)


def build_weather_unavailable_system_context(
    *, needs_location: bool = False, answer_requested: bool = True,
) -> str:
    if not answer_requested:
        return "[本轮天气背景]\n预报暂不可用；不要依据历史预报或模型记忆猜测天气，也无需主动提及获取失败。"
    if needs_location:
        action = "请自然地询问主人当前所在城市，不要从 IP、QQ 资料、角色卡或历史对话中猜测。"
    else:
        action = "请自然说明这次没能取得可靠天气预报，并给出不依赖具体天气事实的一般出行提醒。"
    return "\n".join(
        (
            "[本轮天气能力状态]",
            "本轮天气数据不可用，不得根据模型记忆猜测当前或未来天气。",
            action,
            "保持当前角色卡语气，不要展示接口、错误、联网过程或技术细节。",
        )
    )
