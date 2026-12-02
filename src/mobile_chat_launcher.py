"""Start Android chat on a LAN interface, optionally with QQ on loopback."""

import argparse
import asyncio
from contextlib import ExitStack, contextmanager
from ipaddress import ip_address, ip_network
from pathlib import Path
import secrets
import socket

import uvicorn

LAN_NETWORKS = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.1/32")))
ROLE_NAMES = {"aike": "爱可", "linyin": "凛音", "xiaoling_dad": "宵玲"}


def default_portrait(persona_id):
    name = ROLE_NAMES.get(persona_id, "")
    if not name:
        return None, name
    candidate = Path(__file__).resolve().parents[1] / "立绘" / f"{name}.png"
    return (candidate if candidate.is_file() else None), name


class SecondaryServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        yield


def bind_socket(address, port):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.bind((address, port))
    except BaseException:
        listener.close()
        raise
    return listener


async def serve_mobile(mobile, addresses, mobile_port, qq=None, qq_port=8080):
    with ExitStack() as sockets:
        mobile_sockets = [sockets.enter_context(bind_socket(address, mobile_port)) for address in addresses]
        primary = uvicorn.Server(uvicorn.Config(mobile, access_log=False))
        if qq is None:
            await primary.serve(sockets=mobile_sockets)
            return
        qq_socket = sockets.enter_context(bind_socket("127.0.0.1", qq_port))
        secondary = SecondaryServer(uvicorn.Config(qq))
        mobile_task = asyncio.create_task(primary.serve(sockets=mobile_sockets))
        qq_task = asyncio.create_task(secondary.serve(sockets=[qq_socket]))
        done, _ = await asyncio.wait((mobile_task, qq_task), return_when=asyncio.FIRST_COMPLETED)
        primary.should_exit = secondary.should_exit = True
        await asyncio.gather(mobile_task, qq_task)
        for task in done:
            task.result()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", default=8091, type=int, choices=range(1, 65536), metavar="PORT")
    parser.add_argument("--bot-id", default="")
    parser.add_argument("--persona", default="")
    parser.add_argument("--portrait", type=Path)
    parser.add_argument("--name", default="")
    parser.add_argument("--with-qq", action="store_true")
    parser.add_argument("--serve-loopback", action="store_true", help="Also listen on loopback for Tailscale Serve")
    parser.add_argument("--qq-port", default=8080, type=int)
    parser.add_argument("--new-code", action="store_true")
    args = parser.parse_args()
    try:
        address = ip_address(args.host)
    except ValueError:
        parser.error("--host must be the PC's LAN IPv4 address")
    if not any(address in network for network in LAN_NETWORKS):
        parser.error("--host must be the PC's LAN IPv4 address")
    if args.portrait is not None and not args.portrait.is_file():
        parser.error("--portrait must point to an existing image")

    import bot
    from src.plugins.ai_chat import config
    from src.plugins.ai_chat.mobile_chat import ROOT, create_mobile_app
    from src.plugins.ai_chat.role_cards import role_card_by_key

    bindings = config.persona_routing.bindings
    if not bindings or not config.bot_owner_qq.isdecimal():
        parser.error("Configure BOT_OWNER_QQ and BOT_PERSONA_BINDINGS first")
    bot_id = args.bot_id
    if args.persona:
        matches = [binding for binding in bindings if binding.persona_id == args.persona]
        if len(matches) != 1 or bot_id:
            parser.error("--persona must identify one configured role and cannot be used with --bot-id")
        bot_id = matches[0].bot_self_id
    if not bot_id and len(bindings) == 1:
        bot_id = bindings[0].bot_self_id
    elif not bot_id:
        for index, binding in enumerate(bindings, 1):
            card = role_card_by_key(binding.role_card_key)
            print(f"{index}. {card.title if card else binding.persona_id}")
        try:
            choice = int(input("选择角色编号 / Choose a character: "))
            if not 1 <= choice <= len(bindings):
                raise ValueError()
        except (ValueError, EOFError):
            parser.error("Select a character number or supply --bot-id")
        bot_id = bindings[choice - 1].bot_self_id

    code_path = ROOT / "pairing-code"
    code_path.parent.mkdir(parents=True, exist_ok=True)
    if args.new_code or not code_path.exists():
        code_path.write_text(secrets.token_urlsafe(18), encoding="ascii")
    code = code_path.read_text(encoding="ascii").strip()
    primary = next((binding for binding in bindings if binding.bot_self_id == bot_id), None)
    portrait, name = default_portrait(primary.persona_id if primary else "")
    others = [
        (binding.bot_self_id, *default_portrait(binding.persona_id))
        for binding in bindings
        if binding.bot_self_id != bot_id and binding.persona_id in ROLE_NAMES
    ]
    mobile = create_mobile_app(
        bot_id, code, portrait=args.portrait or portrait, name=args.name or name, additional_roles=others,
    )
    print(f"Android server / 服务器地址: http://{address}:{args.port}", flush=True)
    print(f"Pairing code / 配对码: {code}", flush=True)
    if args.with_qq or args.serve_loopback:
        addresses = [str(address)]
        if args.serve_loopback and not address.is_loopback:
            addresses.append("127.0.0.1")
        qq = bot.driver.server_app if args.with_qq else None
        asyncio.run(serve_mobile(mobile, addresses, args.port, qq, args.qq_port))
    else:
        uvicorn.run(mobile, host=str(address), port=args.port, access_log=False)


if __name__ == "__main__":
    main()
