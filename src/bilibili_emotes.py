"""The native picker catalogue used by Bilibili's own message frontend."""
from __future__ import annotations

import re
import time

from .bilibili_inbox_media import NATIVE_EMOTES
from .bilibili_inbox_transport import direct_inbox_client

_CACHE = {}
_PREFERRED = ("[脱单doge]", "[doge]", "[笑哭]", "[星星眼]", "[喜欢]", "[捂脸]", "[害羞]",
              "[抱拳]", "[打call]", "[大哭]", "[思考]", "[吃瓜]")


def parse_catalogue(payload):
    if not isinstance(payload, dict) or type(payload.get("code")) is not int or payload["code"] != 0:
        raise ValueError("Invalid native emote catalogue")
    data = payload.get("data")
    packages = data.get("packages") if isinstance(data, dict) else None
    if not isinstance(packages, list) or len(packages) > 200:
        raise ValueError("Invalid native emote packages")
    result = {}
    for package in packages:
        if not isinstance(package, dict):
            continue
        rows = package.get("emote", [])
        if not isinstance(rows, list) or len(rows) > 1000:
            continue
        for item in rows:
            if not isinstance(item, dict) or type(item.get("type")) is not int or item["type"] not in {1, 2, 3}:
                continue
            token = item.get("text")
            meta = item.get("meta")
            if not isinstance(meta, dict):
                continue
            size, label = meta.get("size"), meta.get("alias")
            if (not isinstance(token, str) or not re.fullmatch(r"\[[^\[\]\r\n]{1,64}\]", token)
                    or any(ord(c) < 32 for c in token) or type(size) is not int or size not in {1, 2}):
                continue
            if not isinstance(label, str) or not 1 <= len(label) <= 40 or any(ord(c) < 32 for c in label):
                label = token[1:-1]
            result[token] = {"label": label, "size": size}
            if len(result) >= 4000:
                return result
    if not result:
        raise ValueError("Empty native emote catalogue")
    return result


def native_catalogue(binding, home):
    key = (binding.persona_id, binding.role_card_key, binding.aike_mid, binding.owner_mid, str(home.resolve()))
    cached = _CACHE.get(key)
    if cached and cached[0] > time.monotonic():
        return cached[1], cached[2]
    try:
        with direct_inbox_client(binding, home) as account:
            response = account._client.get("https://api.bilibili.com/x/emote/user/panel/web", params={"business": "reply"})
            result = parse_catalogue(account._json(response))
        status = {"status": "loaded", "small": sum(v["size"] == 1 for v in result.values()),
                  "large": sum(v["size"] == 2 for v in result.values())}
        ttl = 3600
    except Exception:
        result = {token: {"label": meaning, "size": 1} for token, meaning in NATIVE_EMOTES.items()}
        status = {"status": "fallback", "small": len(result), "large": 0}
        ttl = 60
    _CACHE[key] = (time.monotonic() + ttl, result, status)
    # Only a few bound accounts may be retained, and nothing is persisted to disk.
    if len(_CACHE) > 8:
        del _CACHE[next(iter(_CACHE))]
    return result, status


def reply_choices(catalogue, current_text):
    """A small native palette, prioritizing the actual emotes in this owner turn."""
    chosen = []
    incoming = re.findall(r"\[[^\[\]\r\n]{1,64}\]", current_text)
    for token in [*incoming, *_PREFERRED]:
        if token in catalogue and token not in chosen:
            chosen.append(token)
        if len(chosen) >= 12:
            break
    large = [token for token, item in catalogue.items() if item["size"] == 2]
    preferred_large = sorted(large, key=lambda token: (not any(word in catalogue[token]["label"] for word in ("好耶", "妙啊", "喜欢", "爱了", "可以", "可爱")), token))
    for token in preferred_large:
        if token not in chosen:
            chosen.append(token)
        if len(chosen) >= 18:
            break
    return {token: ("原生大表情：" if catalogue[token]["size"] == 2 else "原生小表情：") + catalogue[token]["label"]
            for token in chosen}
