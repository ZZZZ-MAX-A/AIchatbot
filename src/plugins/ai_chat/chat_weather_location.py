"""Owner-managed weather presets, kept in ignored local runtime data."""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
from threading import RLock
from uuid import uuid4


WEATHER_LOCATION_PATH = Path(__file__).resolve().parents[3] / "data" / "weather-location.json"
_LOCK = RLock()


class WeatherLocationError(ValueError):
    pass


@dataclass(frozen=True)
class WeatherLocation:
    name: str
    latitude: float
    longitude: float
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class WeatherLocationState:
    locations: tuple[WeatherLocation, ...] = ()
    selected: str = ""


def _label(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 80:
        raise WeatherLocationError("invalid weather location name")
    return "".join(value.split())


def _coordinate(value: object, limit: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WeatherLocationError("invalid weather location coordinate")
    if not math.isfinite(value) or not -limit <= value <= limit:
        raise WeatherLocationError("invalid weather location coordinate")
    return float(value)


def _parse_state(payload: object) -> WeatherLocationState:
    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise WeatherLocationError("invalid weather location store")
    items = payload.get("locations")
    if not isinstance(items, list) or len(items) > 32:
        raise WeatherLocationError("invalid weather location presets")
    locations = []
    labels = set()
    for item in items:
        if not isinstance(item, dict):
            raise WeatherLocationError("invalid weather location preset")
        aliases = item.get("aliases", [])
        if not isinstance(aliases, list) or len(aliases) > 16:
            raise WeatherLocationError("invalid weather location aliases")
        location = WeatherLocation(
            name=_label(item.get("name")),
            latitude=_coordinate(item.get("latitude"), 90),
            longitude=_coordinate(item.get("longitude"), 180),
            aliases=tuple(_label(alias) for alias in aliases),
        )
        new_labels = {label.casefold() for label in (location.name, *location.aliases)}
        if labels & new_labels:
            raise WeatherLocationError("ambiguous weather location presets")
        labels.update(new_labels)
        locations.append(location)
    selected = payload.get("selected", "")
    if not isinstance(selected, str) or selected and selected not in {item.name for item in locations}:
        raise WeatherLocationError("invalid selected weather location")
    return WeatherLocationState(tuple(locations), selected)


def load_weather_locations(*, path: Path | None = None) -> WeatherLocationState:
    store_path = path if path is not None else WEATHER_LOCATION_PATH
    try:
        raw = store_path.read_bytes()
    except FileNotFoundError:
        return WeatherLocationState()
    except OSError as exc:
        raise WeatherLocationError("cannot read weather location settings") from exc
    if len(raw) > 65_536:
        raise WeatherLocationError("weather location settings are too large")
    try:
        return _parse_state(json.loads(raw.decode("utf-8")))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise WeatherLocationError("cannot parse weather location settings") from exc


def save_weather_locations(state: WeatherLocationState, *, path: Path | None = None) -> None:
    payload = {"version": 1, "selected": state.selected, "locations": [
        {"name": item.name, "latitude": item.latitude, "longitude": item.longitude,
         "aliases": list(item.aliases)} for item in state.locations
    ]}
    _parse_state(payload)
    store_path = path if path is not None else WEATHER_LOCATION_PATH
    with _LOCK:
        store_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = store_path.with_name(f".{store_path.name}.{uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, store_path)
        finally:
            temporary.unlink(missing_ok=True)


def resolve_weather_location(config, *, path: Path | None = None) -> WeatherLocation:
    state = load_weather_locations(path=path)
    if state.selected:
        return next(item for item in state.locations if item.name == state.selected)
    return WeatherLocation(
        name=config.chat_weather_default_location.strip(),
        latitude=config.chat_weather_default_latitude,
        longitude=config.chat_weather_default_longitude,
    )


def weather_location_command(config, argument: str, *, path: Path | None = None) -> str:
    argument = "".join(argument.split())
    with _LOCK:
        state = load_weather_locations(path=path)
        choices = "、".join(item.name for item in state.locations) or "暂无预设"
        if argument in {"", "当前", "状态", "列表"}:
            current = resolve_weather_location(config, path=path)
            return (f"当前天气地点：{current.name or '未配置'}。\n可切换地点：{choices}。\n"
                    "用法：/天气地点 地点名称；/天气地点 默认 恢复配置默认地点。")
        if argument == "默认":
            selected = ""
        else:
            match = next((item for item in state.locations if argument.casefold() in {
                label.casefold() for label in (item.name, *item.aliases)
            }), None)
            if match is None:
                return f"没有这个预设地点，可切换：{choices}。\n用 /天气地点 查看当前地点。"
            selected = match.name
        save_weather_locations(WeatherLocationState(state.locations, selected), path=path)
        current = resolve_weather_location(config, path=path)
        return (f"天气地点已切换为：{current.name or '未配置'}。\n"
                "后续聊天使用这个地点的天气背景，两个人格共用，重启后保留。")
