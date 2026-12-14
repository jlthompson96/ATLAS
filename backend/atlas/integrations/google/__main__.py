"""Connect ATLAS to Gmail + Calendar (read) and optionally Gmail send (Phase 6 E4).

    python -m atlas.integrations.google setup CLIENT_JSON   # Desktop-app client -> Keychain
    python -m atlas.integrations.google authorize           # read-only consent (weekly)
    python -m atlas.integrations.google authorize-send      # gmail.send only (separate grant)
    python -m atlas.integrations.google status              # expiry only, never content
    python -m atlas.integrations.google revoke              # revoke at Google, delete Keychain items

Nothing secret is printed: not the client secret, the code or any token. ``status`` prints counts, never mail.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime as dt
import json
import logging
import platform
import secrets
import signal
import sys
import time
import webbrowser
from pathlib import Path

from atlas.integrations.google import api, oauth
from atlas.integrations.google.keychain import (
    CLIENT_ITEM,
    GRANT_ITEM,
    SEND_GRANT_ITEM,
    KeychainStore,
    SecretStore,
    StoreError,
)
from atlas.integrations.google.reader import GoogleReader
from atlas.integrations.google.reauth import GoogleServer, ReauthFlows
from atlas.service_runtime import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_CORE_SOCKET,
    CoreBridge,
    ServiceError,
    SystemdCredsStore,
    credentials_dir,
    systemd_socket,
    until_stopped,
)
from atlas.uipeer import KernelPeer

log = logging.getLogger("atlas.google")


def _now() -> int:
    return time.time_ns() // 1_000_000


def _date(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms / 1000).astimezone().strftime("%a %Y-%m-%d %H:%M")


def _client(store: SecretStore) -> oauth.Client:
    doc = store.get(CLIENT_ITEM)
    if doc is None:
        raise SystemExit("No Google client yet: run `setup CLIENT_JSON` first (docs/runbooks/google-dev.md).")
    return oauth.Client.from_json(doc)


def setup(store: SecretStore, path: Path) -> int:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit(f"Can't read {path.name} as JSON.") from None
    client = oauth.Client.from_download(doc)
    store.put(CLIENT_ITEM, client.to_json())
    print(f"Stored the client ({client.client_id.split('-', 1)[0]}-…) in the Keychain. You can delete {path.name} now.")
    print("Next: authorize  (and authorize-send when you want E4 real send)")
    return 0


def _authorize(
    store: SecretStore,
    *,
    scopes: tuple[str, ...],
    item: str,
    open_browser: bool,
    what: str,
    consent_hint: str,
) -> int:
    client = _client(store)
    state = secrets.token_urlsafe(24)
    verifier, challenge = oauth.pkce()
    receiver = oauth.LoopbackReceiver(state)
    url = oauth.consent_url(client, receiver.redirect_uri, state, challenge, scopes=scopes)
    print(f"Opening Google's consent page in your browser. {consent_hint}")
    print('("Google hasn\'t verified this app" is expected for your own Testing app: Continue.)')
    if not open_browser or not webbrowser.open(url):
        print(f"Open this address in a browser on this Mac:\n{url}")
    code = receiver.wait()
    grant = oauth.exchange(client, code, verifier, receiver.redirect_uri, _now(), scopes=scopes)
    try:
        token, _ = oauth.refresh(client, grant, _now())
        grant = oauth.Grant(
            grant.refresh_token, grant.consented_at, oauth.account_hash(api.mailbox_address(token)), grant.scopes
        )
    except (oauth.OAuthError, api.ApiError):
        print("(Couldn't read which account this is; reconnect later will record it.)")
    if item == SEND_GRANT_ITEM:
        read = store.get(GRANT_ITEM)
        if read is not None and grant.account is not None:
            try:
                read_grant = oauth.Grant.from_json(read)
            except oauth.OAuthError:
                read_grant = None
            if read_grant is not None and read_grant.account is not None and read_grant.account != grant.account:
                oauth.revoke(grant.refresh_token)
                raise oauth.OAuthError("send grant must be the same Google account as the read grant")
    store.put(item, grant.to_json())
    print(f"Authorized ({what}) until about {_date(grant.expires_at)} (Google's 7-day Testing limit).")
    return 0


def authorize(store: SecretStore, *, open_browser: bool = True) -> int:
    code = _authorize(
        store,
        scopes=oauth.SCOPES,
        item=GRANT_ITEM,
        open_browser=open_browser,
        what="read-only",
        consent_hint="It should ask only to READ email and SEE calendars.",
    )
    if code == 0:
        print("A running dev server picks this up at its next mail check (within 2 minutes).")
    return code


def authorize_send(store: SecretStore, *, open_browser: bool = True) -> int:
    code = _authorize(
        store,
        scopes=oauth.SEND_SCOPES,
        item=SEND_GRANT_ITEM,
        open_browser=open_browser,
        what="gmail.send only",
        consent_hint="It should ask only to SEND email on your behalf (not read).",
    )
    if code == 0:
        print("Start the Mac server with --google-send to use this grant (phase6-dev.md).")
    return code


def status(store: SecretStore) -> int:
    client, raw = _client(store), store.get(GRANT_ITEM)
    if raw is None:
        print("Client stored; read grant not authorized yet: run authorize.")
        return 1
    grant = oauth.Grant.from_json(raw)
    auth = oauth.auth_status(grant, _now())
    print(f"Read grant: {auth['status']}, expires about {_date(grant.expires_at)}")
    send_raw = store.get(SEND_GRANT_ITEM)
    if send_raw is None:
        print("Send grant: missing (run authorize-send for E4).")
    else:
        send = oauth.Grant.from_json(send_raw)
        print(f"Send grant: {oauth.auth_status(send, _now())['status']}, expires about {_date(send.expires_at)}")
    try:
        token, _ = oauth.refresh(client, grant, _now())
        unread = api.unread_count(token)
        listed = len(api.mail_ids(token))
        events = len(api.events(token, _now()))
    except oauth.GrantExpired:
        print("Google refused the read grant: run authorize again.")
        return 1
    except (oauth.OAuthError, api.ApiError) as exc:
        print(f"Google isn't answering: {str(exc)[:120]}")
        return 1
    print(
        f"Inbox: {unread} unread; {listed} messages in the last 7 days. Calendar: {events} events in the next 7 days."
    )
    return 0


def revoke(store: SecretStore) -> int:
    for item, label in ((GRANT_ITEM, "read"), (SEND_GRANT_ITEM, "send")):
        raw = store.get(item)
        if raw is None:
            continue
        try:
            oauth.revoke(oauth.Grant.from_json(raw).refresh_token)
            print(f"Revoked {label} grant at Google.")
        except oauth.OAuthError as exc:
            print(
                f"Couldn't reach Google to revoke {label} ({str(exc)[:80]}); "
                "also remove ATLAS at myaccount.google.com/permissions."
            )
        store.delete(item)
    store.delete(CLIENT_ITEM)
    print("Deleted Google Keychain items (client + grants).")
    return 0


def _running_on_macos() -> bool:
    """See ``atlas.core.macmetrics``: ``sys.platform`` is a mypy constant, so don't branch on it inline."""
    return platform.system() == "Darwin"


DEFAULT_STATE_DIR = Path("/var/lib/atlas/google")
DEFAULT_GOOGLE_SOCKET = Path("/run/atlas/google.sock")


async def _serve(args: argparse.Namespace) -> int:
    sock = systemd_socket()
    creds = credentials_dir(Path(args.credentials_dir) if args.credentials_dir else None)
    state_dir = Path(args.state_dir)
    config_dir = Path(args.config_dir)
    store = SystemdCredsStore(creds, state_dir=state_dir, config_dir=config_dir, error_cls=StoreError)

    bridge = CoreBridge(Path(args.core_socket))
    await bridge.start()
    reader = GoogleReader(
        store,
        bridge.publish_panel,
        bridge.publish_items,
        publish_alert=bridge.publish_alert,
    )
    flows = ReauthFlows(store, on_granted=reader.granted, listen=False)
    server = GoogleServer(flows, KernelPeer())
    if sock is not None:
        await server.start(sock=sock)
    else:
        await server.start(Path(args.google_socket))

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    reader_task = asyncio.create_task(reader.run(), name="google-reader")
    try:
        return await until_stopped(stop, reader_task, service="atlas-google", logger=log)
    finally:
        await server.stop()
        await bridge.stop()


def main(argv: list[str] | None = None, store: SecretStore | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.integrations.google")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup").add_argument("client_json", type=Path)
    sub.add_parser("authorize").add_argument("--no-browser", action="store_true", help="print the address instead")
    sub.add_parser("authorize-send").add_argument("--no-browser", action="store_true", help="print the address instead")
    sub.add_parser("status")
    sub.add_parser("revoke")
    serve_p = sub.add_parser("serve", help="run atlas-google on the Pi (systemd-creds + core.sock + google.sock)")
    serve_p.add_argument("--core-socket", default=str(DEFAULT_CORE_SOCKET))
    serve_p.add_argument("--google-socket", default=str(DEFAULT_GOOGLE_SOCKET))
    serve_p.add_argument("--credentials-dir", default=None)
    serve_p.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    serve_p.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    args = ap.parse_args(argv)
    if args.cmd == "serve":
        logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
        try:
            return asyncio.run(_serve(args))
        except ServiceError as exc:
            print(f"atlas-google: {exc}", file=sys.stderr)
            return 2
    if store is None:
        if not _running_on_macos():
            raise SystemExit(
                "This command keeps secrets in the macOS Keychain; on the Pi they come from systemd-creds."
            )
        store = KeychainStore()
    try:
        if args.cmd == "setup":
            return setup(store, args.client_json)
        if args.cmd == "authorize":
            return authorize(store, open_browser=not args.no_browser)
        if args.cmd == "authorize-send":
            return authorize_send(store, open_browser=not args.no_browser)
        if args.cmd == "status":
            return status(store)
        return revoke(store)
    except (oauth.OAuthError, StoreError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
