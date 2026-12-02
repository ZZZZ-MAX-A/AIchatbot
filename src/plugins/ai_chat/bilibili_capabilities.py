"""Current, bound Bilibili abilities and local worker state, without platform I/O."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from src.bilibili_daily_note import BEIJING


CAPABILITY_RULE = (
    "[当前B站能力]\n"
    "你在QQ与B站是同一个爱可，B站专用账号是你自己的平台入口，绑定的是同一位主人。"
    "已接入：浏览首页推荐和关注视频、结合可用字幕和少量视频抽帧理解内容、挑选视频私信分享、收取并回复主人文字私聊、记录当天浏览内容与感想。"
    "抽帧不等于完整观看或听过音频，实际依据以当次记录为准。"
    "主动分享日限3条，回复另算；每批可读主人分享的视频卡片/BV链接1个、图片/表情2张（动图首帧），"
    "可发账号目录中的原生大小表情；语音暂不支持。\n"
    "这些能力由B站后台执行；QQ是否能安排下次浏览，以本轮注册的工具为准。可以自然表达自己的能力，"
    "不能凭口头答应声称已打开、已浏览或已发送。"
    "下方仅为本地状态，不保证网页登录当前有效；停止不代表从未具备能力。\n"
    "B站历史背景中的owner是主人发给你的消息，aike是你在B站发出的消息，都是你自己的经历。"
    "有对应记录就据此接续；未提供某条记录时只能说明尚未看到该记录，不能据此断言没收到，也不能凭空确认已收到。\n"
)


def _worker_state(home, scope, *, inbox=False):
    name = "inbox" if inbox else "autobrowse"
    try:
        session_path = home / (name + "-session.json")
        if not session_path.is_file():
            return {"state": "stopped"}
        session = json.loads(session_path.read_text(encoding="utf-8"))
        if not isinstance(session, dict) or session.get("scope") != scope.key:
            return {"state": "unavailable"}
        if inbox:
            from src.bilibili_inbox import InboxStore
            store = InboxStore(home, scope.key)
        else:
            from src.bilibili_autobrowse import AutoBrowseStore
            store = AutoBrowseStore(home, scope.key)
        if not store.is_running():
            return {"state": "stopped"}
        state = store.state()
        if not state.get("run_id") or state["run_id"] != session.get("run_id"):
            return {"state": "unavailable"}
        phases = {"waiting", "replying", "backoff"} if inbox else {"waiting", "quiet_hours", "browsing"}
        phase = state.get("phase")
        result = {"state": phase if phase in phases else "running"}
        if not inbox:
            result["sharing"] = state.get("send_enabled") is True
        return result
    except Exception:
        # Never expose local identities, paths, database contents or raw errors.
        return {"state": "unavailable"}


def _state_text(state, *, inbox=False):
    labels = {"stopped": "已停止", "unavailable": "状态暂不可确认", "running": "运行中",
              "waiting": "运行中，等待新消息" if inbox else "运行中，等待下一轮",
              "replying": "运行中，正在回复", "backoff": "运行中，异常等待重查",
              "quiet_hours": "运行中，处于浏览休息时段", "browsing": "运行中，正在浏览"}
    text = labels[state["state"]]
    if not inbox and "sharing" in state:
        text += "，主动分享" + ("已开启" if state["sharing"] else "未开启")
    return text


def bound_qq_bilibili(config, *, conversation, owner_id: str, home=None, root=None):
    """Trusted runtime identity gate shared by background context and action tools."""
    if (conversation.chat_type != "private" or conversation.configuration_error
            or str(owner_id) != str(config.bot_owner_qq)):
        return None, "not_owner_private"
    try:
        from src.bilibili_connector import BindingStore, connector_home
        from src.bilibili_memory import open_pinned_history
        home = home or connector_home()
        if not (home / "binding.json").is_file() or not (home / "memory-binding.json").is_file():
            return None, "not_bound"
        binding = BindingStore(home / "binding.json").load()
        _, scope, qq_scope = open_pinned_history(binding, config, root=root, home=home)
        if (conversation.bot_self_id != qq_scope.qq_bot or conversation.persona_id != binding.persona_id
                or conversation.role_card_key != binding.role_card_key or conversation.runtime_session_key != qq_scope.session):
            return None, "identity_mismatch"
        return (binding, scope, home), "included"
    except Exception:
        return None, "unavailable"


def qq_bilibili_capabilities(config, *, conversation, owner_id: str,
                             home: Path | None = None, root: Path | None = None,
                             now: datetime | None = None) -> tuple[str, dict]:
    """Validate the same private persona mapping; do not read or write QQ memory."""
    bound, status = bound_qq_bilibili(config, conversation=conversation, owner_id=owner_id, home=home, root=root)
    if not bound:
        return "", {"status": status}
    binding, scope, home = bound
    try:
        browse = _worker_state(home, scope)
        inbox = _worker_state(home, scope, inbox=True)
        now = now or datetime.now(timezone.utc)
        text = (CAPABILITY_RULE + "状态检查时间：" + now.astimezone(BEIJING).isoformat(timespec="seconds")
                + "；浏览：" + _state_text(browse) + "；私聊：" + _state_text(inbox, inbox=True) + "。")
        return text, {"status": "included", "characters": len(text),
                      "browse": browse, "inbox": inbox, "qq_direct_platform_tools_available": False,
                      "qq_browse_intent_tools": "per_turn"}
    except Exception:
        return "", {"status": "unavailable"}
