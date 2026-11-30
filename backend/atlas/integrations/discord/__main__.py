"""Connect ATLAS to Discord, read-only, in your own terminal (docs/runbooks/discord-dev.md).

    python -m atlas.integrations.discord setup --token-file PATH --channel ID[:label] ...
    python -m atlas.integrations.discord status
    python -m atlas.integrations.discord revoke

Nothing secret is printed: not the bot token. ``status`` prints counts and channel IDs, never message text.
The token is read from a file (never argv); delete the file after setup.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from atlas.integrations.discord import api
from atlas.integrations.discord.keychain import CHANNELS_ITEM, TOKEN_ITEM, KeychainStore, SecretStore, StoreError
from atlas.integrations.discord.reader import (
    MAX_CHANNELS,
    AllowedChannel,
    channels_payload,
    parse_channels,
    parse_token,
)

MAX_TOKEN_FILE = 4096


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


def setup(store: SecretStore, token_file: Path, channel_specs: list[str]) -> int:
    if not channel_specs:
        raise SystemExit("At least one --channel ID[:label] is required (threat T2: channel allowlist).")
    if len(channel_specs) > MAX_CHANNELS:
        raise SystemExit(f"At most {MAX_CHANNELS} channels.")
    try:
        if not token_file.is_file():  # not a FIFO or a device (review N8)
            raise OSError
        with token_file.open("rb") as fh:
            token = fh.read(MAX_TOKEN_FILE + 1).decode("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise SystemExit(f"Can't read {token_file.name}.") from None
    if not 20 <= len(token) <= 200 or any(c.isspace() for c in token):
        raise SystemExit("Token file doesn't look like a Discord bot token.")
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


def status(store: SecretStore) -> int:
    token = parse_token(store.get(TOKEN_ITEM))
    channels = parse_channels(store.get(CHANNELS_ITEM))
    if token is None:
        print("No Discord reader token yet: run setup (docs/runbooks/discord-dev.md).")
        return 1
    if not channels:
        print("Token stored; no channel allowlist: run setup with --channel …")
        return 1
    try:
        name = api.verify_token(token)
        total = 0
        for ch in channels:
            total += len(api.channel_messages(token, ch.id, limit=10))
    except api.AccessExpired:
        print("Discord rejected the token: reset it in the Developer Portal and run setup again.")
        return 1
    except api.ApiError as exc:
        print(f"Discord isn't answering: {str(exc)[:120]}")
        return 1
    ids = ", ".join(f"{c.label} ({c.id})" for c in channels)
    print(f"Bot: {name}. Allowlist: {ids}.")
    print(f"Recent messages sampled: {total} across {len(channels)} channel(s) (counts only).")
    return 0


def revoke(store: SecretStore) -> int:
    store.delete(TOKEN_ITEM)
    store.delete(CHANNELS_ITEM)
    print("Deleted the reader token and channel allowlist from the Keychain.")
    print("Also reset the bot token in Discord's Developer Portal (theft runbook).")
    return 0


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
    sub.add_parser("status")
    sub.add_parser("revoke")
    args = ap.parse_args(argv)
    if store is None:
        if sys.platform != "darwin":
            raise SystemExit(
                "This command keeps secrets in the macOS Keychain; on the Pi they come from systemd-creds."
            )
        store = KeychainStore()
    try:
        if args.cmd == "setup":
            return setup(store, args.token_file, list(args.channel))
        if args.cmd == "status":
            return status(store)
        return revoke(store)
    except StoreError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
