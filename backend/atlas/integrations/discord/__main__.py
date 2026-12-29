"""Connect ATLAS to Discord in your own terminal (docs/runbooks/discord-dev.md).

    python -m atlas.integrations.discord setup --token-file PATH --channel ID[:label] ...
    python -m atlas.integrations.discord setup-poster --token-file PATH --channel ID[:label]
    python -m atlas.integrations.discord status
    python -m atlas.integrations.discord revoke

Reader and poster are separate Keychain items and separate Discord apps. ``setup`` never touches the
poster; ``setup-poster`` never touches the reader. Nothing secret is printed. Tokens are read from a
file (never argv); delete the file after setup.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hmac
import logging
import platform
import sys
from pathlib import Path

from atlas.integrations.discord import api
from atlas.integrations.discord.keychain import (
    CHANNELS_ITEM,
    POSTER_ITEM,
    TOKEN_ITEM,
    KeychainStore,
    SecretStore,
    StoreError,
)
from atlas.integrations.discord.notify import parse_poster
from atlas.integrations.discord.reader import (
    MAX_CHANNELS,
    AllowedChannel,
    DiscordReader,
    channels_payload,
    parse_channels,
    parse_token,
)
from atlas.service_runtime import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_CORE_SOCKET,
    CoreBridge,
    ServiceError,
    SystemdCredsStore,
    credentials_dir,
    until_stopped,
)

log = logging.getLogger("atlas.discord")

MAX_TOKEN_FILE = 4096


def _read_token_file(token_file: Path) -> str:
    try:
        if not token_file.is_file():  # not a FIFO or a device (review N8)
            raise OSError
        with token_file.open("rb") as fh:
            token = fh.read(MAX_TOKEN_FILE + 1).decode("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise SystemExit(f"Can't read {token_file.name}.") from None
    if not 20 <= len(token) <= 200 or any(c.isspace() for c in token):
        raise SystemExit("Token file doesn't look like a Discord bot token.")
    return token


def _parse_channel(spec: str) -> AllowedChannel:
    if ":" in spec:
        cid, label = spec.split(":", 1)
    else:
        cid, label = spec, f"#{spec[-4:]}"
    cid, label = cid.strip(), label.strip()
    if not api.SNOWFLAKE.fullmatch(cid):
        raise SystemExit(f"Channel id {cid!r} must be a Discord snowflake (digits only).")
    if not label.startswith("#"):
        label = "#" + label
    if not 1 <= len(label) <= 80:
        raise SystemExit("Channel label is too long.")
    return AllowedChannel(cid, label)


def _refuse_shared_token(store: SecretStore, token: str, other_item: str, role: str) -> None:
    """The reader bot (no Send Messages) and the poster bot must be two bots: refuse one token for both."""
    other = store.get(other_item)
    stored = other.get("token") if isinstance(other, dict) else None
    if isinstance(stored, str) and hmac.compare_digest(stored.encode(), token.encode()):
        raise SystemExit(
            f"That is the {role} bot's token. Create a separate bot: the reader may never send, "
            "and the poster never reads (docs/runbooks/phase6-dev.md)."
        )


def setup(store: SecretStore, token_file: Path, channel_specs: list[str]) -> int:
    if not channel_specs:
        raise SystemExit("At least one --channel ID[:label] is required (threat T2: channel allowlist).")
    if len(channel_specs) > MAX_CHANNELS:
        raise SystemExit(f"At most {MAX_CHANNELS} channels.")
    token = _read_token_file(token_file)
    _refuse_shared_token(store, token, POSTER_ITEM, "poster")
    channels = [_parse_channel(s) for s in channel_specs]
    if len({c.id for c in channels}) != len(channels):
        raise SystemExit("A channel is listed twice.")
    try:
        name = api.verify_token(token)
    except api.AccessExpired:
        raise SystemExit("Discord rejected the token.") from None
    except api.ApiError as exc:
        raise SystemExit(f"Discord isn't answering: {str(exc)[:120]}") from None
    store.put(TOKEN_ITEM, {"token": token})
    store.put(CHANNELS_ITEM, channels_payload(channels))
    print(f"Stored the reader bot ({name!r}) and {len(channels)} channel(s) in the Keychain.")
    print(f"You can delete {token_file.name} now.")
    print("Next: run the dev server with --discord (docs/runbooks/discord-dev.md).")
    return 0


def setup_poster(store: SecretStore, token_file: Path, channel_spec: str) -> int:
    """Store a *separate* bot that may Send Messages in one notify channel (pending-approval notices)."""
    token = _read_token_file(token_file)
    _refuse_shared_token(store, token, TOKEN_ITEM, "reader")
    channel = _parse_channel(channel_spec)
    try:
        name = api.verify_token(token)
    except api.AccessExpired:
        raise SystemExit("Discord rejected the poster token.") from None
    except api.ApiError as exc:
        raise SystemExit(f"Discord isn't answering: {str(exc)[:120]}") from None
    print(f"Authenticated as poster bot {name!r}; posting a test message to {channel.label}…")
    try:
        api.create_message(
            token,
            channel.id,
            "ATLAS: poster bot connected. You will get a notice here when an action needs HUD approval.",
        )
    except api.AccessExpired:
        raise SystemExit("Discord rejected the poster token when posting.") from None
    except api.Forbidden:
        raise SystemExit(
            "Cannot post in that channel (403). Invite this bot with View Channel + Send Messages "
            "(keep the reader bot without Send Messages)."
        ) from None
    except api.ApiError as exc:
        raise SystemExit(f"Discord isn't answering while posting: {str(exc)[:120]}") from None
    store.put(
        POSTER_ITEM,
        {"token": token, "notify_channel_id": channel.id, "notify_label": channel.label},
    )
    print(f"Stored the poster bot ({name!r}) and notify channel {channel.label} in the Keychain.")
    print(f"You can delete {token_file.name} now.")
    print("Next: run the dev server with --discord-notify and/or --discord-post (phase6-dev.md).")
    return 0


def status(store: SecretStore) -> int:
    token = parse_token(store.get(TOKEN_ITEM))
    channels = parse_channels(store.get(CHANNELS_ITEM))
    rc = 0
    if token is None:
        print("No Discord reader token yet: run setup (docs/runbooks/discord-dev.md).")
        rc = 1
    elif not channels:
        print("Token stored; no channel allowlist: run setup with --channel …")
        rc = 1
    else:
        try:
            name = api.verify_token(token)
            total = 0
            for ch in channels:
                total += len(api.channel_messages(token, ch.id, limit=10))
        except api.AccessExpired:
            print("Discord rejected the reader token: reset it in the Developer Portal and run setup again.")
            return 1
        except api.ApiError as exc:
            print(f"Discord isn't answering (reader): {str(exc)[:120]}")
            return 1
        ids = ", ".join(f"{c.label} ({c.id})" for c in channels)
        print(f"Reader bot: {name}. Allowlist: {ids}.")
        print(f"Recent messages sampled: {total} across {len(channels)} channel(s) (counts only).")

    try:
        poster_raw = store.get(POSTER_ITEM)
    except StoreError as exc:
        print(f"Poster: Keychain error: {exc}")
        return 1
    cfg = parse_poster(poster_raw if isinstance(poster_raw, dict) else None)
    if cfg is None:
        print("Poster: not configured (pending-approval Discord notices off; run setup-poster).")
    else:
        ptoken, cid, label = cfg
        try:
            pname = api.verify_token(ptoken)
        except api.AccessExpired:
            print("Discord rejected the poster token: reset it and run setup-poster again.")
            return 1
        except api.ApiError as exc:
            print(f"Discord isn't answering (poster): {str(exc)[:120]}")
            return 1
        print(f"Poster bot: {pname}. Notify channel: {label} ({cid}).")
    return rc


def revoke(store: SecretStore) -> int:
    store.delete(TOKEN_ITEM)
    store.delete(CHANNELS_ITEM)
    store.delete(POSTER_ITEM)
    print("Deleted the reader token, channel allowlist, and poster credentials from the Keychain.")
    print("Also reset both bot tokens in Discord's Developer Portal (theft runbook).")
    return 0


DEFAULT_STATE_DIR = Path("/var/lib/atlas/discord")


async def _serve(args: argparse.Namespace) -> int:
    import signal

    creds = credentials_dir(Path(args.credentials_dir) if args.credentials_dir else None)
    store = SystemdCredsStore(
        creds,
        state_dir=Path(args.state_dir),
        config_dir=Path(args.config_dir),
        error_cls=StoreError,
    )
    bridge = CoreBridge(Path(args.core_socket))
    await bridge.start()
    reader = DiscordReader(store, bridge.publish_panel, bridge.publish_items)

    async def publish_inbound(payload: dict[str, object]) -> bool:
        reply = await bridge.call(
            "discord.inbound",
            message_id=payload.get("message_id"),
            author_id=payload.get("author_id"),
            channel_id=payload.get("channel_id"),
            text=payload.get("text"),
        )
        if reply is None:
            return False
        if reply.get("ok"):
            # Core accepts the DM before the turn finishes, so this call stays inside the 10 s timeout.
            # accepted means core stored the DM and will finish it, or resume it after a restart.
            return True
        # Busy and rate limits should be retried. Other refusals are final for this message.
        return reply.get("code") not in {"BUSY", "RATE_LIMITED"}

    from atlas.integrations.discord.inbound import DiscordInbound

    inbound = DiscordInbound(store, publish_inbound)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    reader_task = asyncio.create_task(reader.run(), name="discord-reader")
    inbound_task = asyncio.create_task(inbound.run(), name="discord-inbound")
    try:
        return await until_stopped(stop, reader_task, service="atlas-discord", logger=log)
    finally:
        inbound_task.cancel()
        await bridge.stop()


def main(argv: list[str] | None = None, store: SecretStore | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.integrations.discord")
    sub = ap.add_subparsers(dest="cmd", required=True)
    setup_p = sub.add_parser("setup", help="store the reader bot token and channel allowlist in the Keychain")
    setup_p.add_argument(
        "--token-file",
        type=Path,
        required=True,
        help="file whose only contents are the bot token (never pass the token on the command line)",
    )
    setup_p.add_argument(
        "--channel",
        action="append",
        default=[],
        metavar="ID[:label]",
        help="allowlisted channel snowflake, optionally with a label (repeatable)",
    )
    poster_p = sub.add_parser(
        "setup-poster",
        help="store a separate poster bot + one notify channel (Send Messages); test-posts once",
    )
    poster_p.add_argument(
        "--token-file",
        type=Path,
        required=True,
        help="file whose only contents are the *poster* bot token",
    )
    poster_p.add_argument(
        "--channel",
        required=True,
        metavar="ID[:label]",
        help="channel snowflake where ATLAS posts pending-approval notices",
    )
    sub.add_parser("status")
    sub.add_parser("revoke")
    serve_p = sub.add_parser("serve", help="run atlas-discord on the Pi (systemd-creds + core.sock)")
    serve_p.add_argument("--core-socket", default=str(DEFAULT_CORE_SOCKET))
    serve_p.add_argument("--credentials-dir", default=None)
    serve_p.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    serve_p.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    args = ap.parse_args(argv)
    if args.cmd == "serve":
        logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
        try:
            return asyncio.run(_serve(args))
        except ServiceError as exc:
            print(f"atlas-discord: {exc}", file=sys.stderr)
            return 2
    if store is None:
        # platform.system(), not sys.platform: mypy treats sys.platform as a constant.
        if platform.system() != "Darwin":
            raise SystemExit(
                "This command keeps secrets in the macOS Keychain; on the Pi they come from systemd-creds."
            )
        store = KeychainStore()
    try:
        if args.cmd == "setup":
            return setup(store, args.token_file, list(args.channel))
        if args.cmd == "setup-poster":
            return setup_poster(store, args.token_file, args.channel)
        if args.cmd == "status":
            return status(store)
        return revoke(store)
    except StoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
