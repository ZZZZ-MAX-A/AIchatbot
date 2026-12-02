"""Readable controls for the double-click Bilibili launchers."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "scripts" / "bilibili_autobrowse.py"
BEIJING = timezone(timedelta(hours=8))
ERROR_RESULTS = {"error", "blocked", "delivery_failed_or_unknown"}


def timestamp(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
            return parsed.replace(tzinfo=BEIJING).timestamp() if parsed.tzinfo is None else parsed.timestamp()
        except ValueError:
            pass
    return None


def clock_text(value) -> str:
    stamp = timestamp(value)
    return datetime.fromtimestamp(stamp, BEIJING).strftime("%m-%d %H:%M:%S") if stamp is not None else "未记录"


def duration(seconds: float) -> str:
    minutes = max(1, math.ceil(seconds / 60))
    hours, minutes = divmod(minutes, 60)
    return (f"{hours} 小时" if hours else "") + (f"{minutes} 分钟" if minutes else "")


def browse_reason(state: dict, now: float) -> str:
    """Explain scheduling independently of sharing quota and stale worker phases."""
    if not state.get("running"):
        return "后台已停止，不会继续浏览；双击“启动B站自动浏览.cmd”恢复。"
    if state.get("phase") == "browsing":
        return "正在执行本轮浏览，结果尚未完成。"
    policy = state.get("policy") or {}
    rounds = state.get("today", {}).get("rounds", 0)
    limit = policy.get("max_rounds_per_day")
    if limit is not None and rounds >= limit:
        return "今日浏览轮次已用完，今天不再刷；等待次日计划时间（不是分享冷却）。"
    hour = datetime.fromtimestamp(now, BEIJING).hour
    start, end = policy.get("quiet_start_hour"), policy.get("quiet_end_hour")
    if start is not None and end is not None:
        quiet = (start <= hour < end if start < end else hour >= start or hour < end) if start != end else False
        if quiet:
            return "处于夜间休息时段，等待恢复浏览；私聊回复单独运行。"
    due = timestamp(state.get("next_due"))
    if due is not None and now - due > 120:
        return "已超过计划时间 2 分钟，尚未记录新一轮开始；若持续如此，请检查浏览日志。"
    if due is not None and due <= now:
        return "已到计划时间，等待后台开始下一轮。"
    if state.get("last_result") in ERROR_RESULTS and due is not None:
        return "上轮异常，正在等待计划重试；最近一次结果见下方。"
    if due is not None:
        return "正常等待下一轮浏览。"
    return "后台运行中，暂未取得下次计划时间。"


def round_outcome(result, delivery=None) -> str:
    problems = {
        "error": "本轮失败：读取、模型处理或内容校验异常，需查看诊断日志定位",
        "blocked": "本轮记录到平台限制 / 风控信号",
        "delivery_failed_or_unknown": "分享提交失败或结果不明，不会自动重复发送",
        "cancelled": "本轮已取消",
        "interrupted": "本轮曾中断，未计入成功浏览额度",
        "in_progress": "尚无完成记录（可能仍在执行，或曾中断）",
    }
    if delivery == "sent":
        extra = problems.get(result) or ("部分来源异常" if result == "partial" else "")
        return "已向主人提交视频分享（平台接受）" + ("；" + extra if extra else "")
    if result in problems:
        return problems[result]
    if result not in {"ok", "partial"}:
        return "结果未记录或暂无法识别，请查看浏览日志"
    deliveries = {
        "no_eligible_video": "浏览已完成，本轮没有可发送的视频（未选中、内容依据不足或不值得分享等）",
        "cooldown": "浏览已完成，有可分享视频，但两小时分享间隔未到",
        "daily_limit": "浏览已完成，有可分享视频，但今日主动分享额度已满",
        "disabled": "浏览已完成，主动分享未开启",
        "quiet_hours": "浏览已完成，提交分享时已进入休息时段",
        "cancelled": "浏览已完成，发送前收到停止请求",
        "failed_or_unknown": "分享提交失败或结果不明，不会自动重复发送",
    }
    text = deliveries.get(delivery, "本轮浏览完成；该轮详细分享结果未记录")
    return text + ("；部分来源异常" if result == "partial" else "")


def control(command: str, *, inbox=False) -> dict:
    entry = ROOT / "scripts" / "bilibili_inbox.py" if inbox else ENTRY
    result = subprocess.run(
        [sys.executable, str(entry), command], cwd=ROOT,
        capture_output=True, encoding="utf-8", errors="replace", timeout=15,
    )
    if result.returncode:
        raise RuntimeError("control_failed")
    records = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    if not records or not all(isinstance(record, dict) for record in records):
        raise RuntimeError("invalid_status")
    return {key: value for record in records for key, value in record.items()}


def show_status(state: dict, *, inbox=False) -> None:
    if inbox:
        print("私聊回复：" + ("运行中" if state.get("running") else "已停止"))
        if state.get("running"):
            print("当前阶段：" + {"waiting": "等待新消息", "replying": "正在回复", "backoff": "连接异常，等待下次尝试"}.get(state.get("phase"), "初始化"))
            if state.get("next_poll"):
                print("下次收件检查：" + str(state["next_poll"]))
        counts = state.get("counts", {})
        print(f"待处理消息：{counts.get('pending_messages', 0)}；已回复：{counts.get('sent', 0)}；发送结果不明：{counts.get('unknown', 0)}")
        print("关闭本窗口不会停止后台；双击“停止B站自动浏览.cmd”可一起停止浏览和私聊回复。")
        return
    now = timestamp(state.get("checked_at")) or time.time()
    print("爱可 B 站状态快照：" + clock_text(now) + "（北京时间）")
    print("自动浏览：" + ("运行中" if state.get("running") else "已停止"))
    print("现在为什么没刷：" + browse_reason(state, now))
    if state.get("running"):
        due = timestamp(state.get("next_due"))
        if due is not None:
            print("下次计划浏览：" + clock_text(due) + ("（约 " + duration(due - now) + "后）" if due > now else "（已到时间）"))
    elif state.get("next_due"):
        print("停止前保存的计划：" + clock_text(state["next_due"]) + "（后台停止期间不会执行）")
    policy = state.get("policy") or {}
    today = state.get("today")
    if today is not None:
        used, limit = today.get("rounds", 0), policy.get("max_rounds_per_day")
        print("今日成功浏览：" + (f"{used} / {limit}，剩余 {max(0, limit - used)} 轮" if limit is not None else f"{used} 轮，上限读取失败"))
        print(f"今日尝试：{today.get('attempts', used)} 轮；失败 / 中断：{today.get('failed_rounds', 0)} 轮（不占成功额度）。")
        print("  正常浏览但未分享仍算成功一轮；失败可能已消耗模型 token，仍按异常间隔等待。")
        if today.get("unfinished_rounds"):
            print(f"  今日有 {today['unfinished_rounds']} 轮尚无完成记录，可能仍在执行或曾中断。")
    print()
    print("主动私信分享：" + ("已开启" if state.get("send_enabled") else "未开启（仅浏览）")
          + ("（后台已停止，当前不会发送）" if not state.get("running") else ""))
    quota = state.get("share_quota")
    if quota:
        print(f"今天分享额度：已占用 {quota['used_today']} / {quota['daily_limit']}，剩余 {quota['remaining_today']}")
        cooldown = quota.get("cooldown_remaining_seconds", 0)
        print("分享间隔：" + ("冷却中，还需约 " + duration(cooldown) if cooldown > 0 else "当前没有分享冷却"))
        if quota.get("legacy_uncertain_today"):
            print("  含历史分类不明的发送记录，额度按保守口径占用。")
    else:
        print("分享额度 / 冷却：读取失败，当前无法确认。")
    print("  每日最多分享 3 条是上限，不要求发满；分享冷却不代表停止浏览。")
    print()
    if state.get("last_completed_at"):
        print("最近完成浏览：" + clock_text(state["last_completed_at"]))
        print("最近一次结果：" + round_outcome(state.get("last_result"), state.get("last_delivery")))
        counts = state.get("last_browse_counts") or {}
        if counts:
            print(f"  候选 {counts.get('candidates', 0)} 条；已尝试理解 {counts.get('processed', 0)} 条；"
                  f"成功理解 {counts.get('understood', 0)} 条；可分享 {counts.get('eligible', 0)} 条。")
        if state.get("last_result") in ERROR_RESULTS and state.get("log_path"):
            print("浏览日志：" + state["log_path"])
    else:
        print("最近完成浏览：尚无记录。")
    recent = state.get("recent_rounds", [])
    if recent:
        print("最近几轮（最多 6 轮，新到旧；仅自动浏览）：")
        for row in recent:
            # Only the last completed state's delivery has reliable per-round attribution.
            completed = timestamp(row.get("completed"))
            last_completed = timestamp(state.get("last_completed_at"))
            matches = (row.get("id") == state.get("last_round_id") and completed is not None
                       and last_completed is not None and int(completed) == int(last_completed))
            delivery = row.get("delivery_status") or (state.get("last_delivery") if matches else None)
            outcome = round_outcome(row.get("status"), delivery)
            counts = row.get("browse_counts") or {}
            if counts:
                outcome += f"；成功理解 {counts.get('understood', 0)} 条"
            print("  " + clock_text(row.get("started")) + "  " + outcome)
    elif state.get("recent_rounds_status") == "unavailable":
        print("最近几轮：历史读取失败，以上即时状态仍可参考。")
    if policy:
        low, high = policy["min_interval_minutes"], policy["max_interval_minutes"]
        interval = str(low) if low == high else f"{low}–{high}"
        print(f"配置规则：浏览间隔 {interval} 分钟；异常等待 {policy['error_backoff_minutes']} 分钟；"
              f"休息 {policy['quiet_start_hour']:02d}:00–{policy['quiet_end_hour']:02d}:00（修改配置需重启生效）。")
    print("此窗口为打开时的快照，重新双击可刷新。关闭窗口不会停止后台。")
    print()


def stop(*, inbox=False) -> int:
    targets = (True,) if inbox else (False, True)
    pending = {}
    failed = False
    # Request both stops before waiting for either worker to finish.
    for target in targets:
        name = "私聊回复" if target else "自动浏览"
        try:
            result = control("stop", inbox=target)
            if result.get("status") == "not_running":
                print(name + "已经停止，无需重复操作。")
            elif result.get("status") in {"stop_requested", "starting_retry_stop"}:
                pending[target] = result["status"]
                print("正在停止" + name + "，当前请求可能需要先完成……", flush=True)
            else:
                raise RuntimeError("unexpected_stop_status")
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            failed = True
            print(name + "停止请求未完成，请查看对应状态和日志。", file=sys.stderr)
    deadline = time.monotonic() + 15
    while pending and time.monotonic() < deadline:
        time.sleep(1)
        for target, stop_status in list(pending.items()):
            name = "私聊回复" if target else "自动浏览"
            try:
                state = control("status", inbox=target)
                if not state.get("running"):
                    print(name + "已停止。")
                    del pending[target]
                elif stop_status == "starting_retry_stop":
                    result = control("stop", inbox=target)
                    if result.get("status") == "not_running":
                        print(name + "已停止。")
                        del pending[target]
                    elif result.get("status") in {"stop_requested", "starting_retry_stop"}:
                        pending[target] = result["status"]
                    else:
                        raise RuntimeError("unexpected_stop_status")
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                failed = True
                del pending[target]
                print(name + "状态未能确认，请稍后查看。", file=sys.stderr)
    for target, stop_status in pending.items():
        name = "私聊回复" if target else "自动浏览"
        if stop_status == "starting_retry_stop":
            failed = True
            print(name + "仍在初始化，停止请求尚未提交；请稍后再次双击停止入口。")
        else:
            print(name + "停止请求已提交，正在等待当前请求收尾。")
    print("停止操作不会关闭专用 Edge 或 QQ。")
    return int(failed)


def show_workers(*, inbox=False, require_running=False) -> int:
    failed = False
    for target in ((True,) if inbox else (False, True)):
        try:
            state = control("status", inbox=target)
            show_status(state, inbox=target)
            if require_running and not state.get("running"):
                failed = True
                print(("私聊回复" if target else "自动浏览") + "后台未启动，请检查后重试。", file=sys.stderr)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
            failed = True
            print(("私聊回复" if target else "自动浏览") + "状态读取失败，请查看对应日志。", file=sys.stderr)
    return int(failed)


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("start", "status", "stop"))
    parser.add_argument("--inbox", action="store_true", help="control private replies instead of browsing")
    args = parser.parse_args(argv)
    try:
        if args.command == "stop":
            return stop(inbox=args.inbox)
        if args.command == "start":
            print("正在启动爱可" + ("私聊回复" if args.inbox else "自动浏览和私聊回复") + "，请稍候……", flush=True)
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(ROOT / "scripts" / ("start-bilibili-inbox.ps1" if args.inbox else "start-bilibili.ps1")), "-Background"], cwd=ROOT,
            )
            if result.returncode:
                print("启动未完成。若提示未登录，请在爱可专用 Edge 中登录后再次双击启动入口。")
                show_workers(inbox=args.inbox)
                return result.returncode
            # A launcher returning is insufficient: both requested workers must be alive.
            return show_workers(inbox=args.inbox, require_running=True)
        return show_workers(inbox=args.inbox)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        print("操作未能完成，请查看对应的浏览/私聊日志，或使用说明中的原始控制命令。", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已关闭控制操作；已提交的后台任务和停止请求不受影响。")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
