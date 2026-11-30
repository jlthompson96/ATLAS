"""Connect ATLAS to Gmail + Calendar, read-only, in your own terminal (docs/runbooks/google-dev.md).

    python -m atlas.integrations.google setup CLIENT_JSON   # the Desktop-app client from Google Cloud -> Keychain
    python -m atlas.integrations.google authorize           # browser consent (weekly, Testing status)
    python -m atlas.integrations.google status              # expiry and counts only, never content
    python -m atlas.integrations.google revoke              # revoke at Google, delete from the Keychain

Nothing secret is printed: not the client secret, the code or any token. ``status`` prints counts, never mail.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import secrets
import sys
import time
import webbrowser
from pathlib import Path

from atlas.integrations.google import api, oauth
from atlas.integrations.google.keychain import CLIENT_ITEM, GRANT_ITEM, KeychainStore, SecretStore, StoreError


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
    print("Next: authorize")
    return 0


def authorize(store: SecretStore, *, open_browser: bool = True) -> int:
    client = _client(store)
    state = secrets.token_urlsafe(24)
    verifier, challenge = oauth.pkce()
    receiver = oauth.LoopbackReceiver(state)
    url = oauth.consent_url(client, receiver.redirect_uri, state, challenge)
    print("Opening Google's consent page in your browser. It should ask only to READ email and SEE calendars.")
    print('("Google hasn\'t verified this app" is expected for your own Testing app: Continue.)')
    if not open_browser or not webbrowser.open(url):
        print(f"Open this address in a browser on this Mac:\n{url}")
    code = receiver.wait()
    grant = oauth.exchange(client, code, verifier, receiver.redirect_uri, _now())
    try:  # account pinning: a HUD reconnect must be for this same account (only the hash is kept)
        token, _ = oauth.refresh(client, grant, _now())
        grant = oauth.Grant(grant.refresh_token, grant.consented_at, oauth.account_hash(api.mailbox_address(token)))
    except (oauth.OAuthError, api.ApiError):
        print("(Couldn't read which account this is; the first reconnect from the HUD will record it.)")
    store.put(GRANT_ITEM, grant.to_json())
    print(f"Authorized, read-only, until about {_date(grant.expires_at)} (Google's 7-day Testing limit).")
    print("A running dev server picks this up at its next mail check (within 2 minutes).")
    return 0


def status(store: SecretStore) -> int:
    client, raw = _client(store), store.get(GRANT_ITEM)
    if raw is None:
        print("Client stored; not authorized yet: run authorize.")
        return 1
    grant = oauth.Grant.from_json(raw)
    auth = oauth.auth_status(grant, _now())
    print(f"Grant: {auth['status']}, expires about {_date(grant.expires_at)}")
    try:
        token, _ = oauth.refresh(client, grant, _now())
        unread = api.unread_count(token)
        listed = len(api.mail_ids(token))
        events = len(api.events(token, _now()))
    except oauth.GrantExpired:
        print("Google refused the grant: run authorize again.")
        return 1
    except (oauth.OAuthError, api.ApiError) as exc:
        print(f"Google isn't answering: {str(exc)[:120]}")
        return 1
    print(
        f"Inbox: {unread} unread; {listed} messages in the last 7 days. Calendar: {events} events in the next 7 days."
    )
    return 0


def revoke(store: SecretStore) -> int:
    raw = store.get(GRANT_ITEM)
    if raw is not None:
        try:
            oauth.revoke(oauth.Grant.from_json(raw).refresh_token)
            print("Revoked at Google.")
        except oauth.OAuthError as exc:
            print(
                f"Couldn't reach Google to revoke ({str(exc)[:80]}); also remove ATLAS at myaccount.google.com/permissions."
            )
    store.delete(GRANT_ITEM)
    store.delete(CLIENT_ITEM)
    print("Deleted the grant and the client from the Keychain.")
    return 0


def main(argv: list[str] | None = None, store: SecretStore | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.integrations.google")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("setup").add_argument("client_json", type=Path)
    sub.add_parser("authorize").add_argument("--no-browser", action="store_true", help="print the address instead")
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
            return setup(store, args.client_json)
        if args.cmd == "authorize":
            return authorize(store, open_browser=not args.no_browser)
        if args.cmd == "status":
            return status(store)
        return revoke(store)
    except (oauth.OAuthError, StoreError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
