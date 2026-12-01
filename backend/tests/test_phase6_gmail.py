"""Phase 6 E4: GmailSender + gmail.send scope separation."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from atlas.executor.senders import GmailSender, SendOutcome
from atlas.integrations.google import api, oauth
from atlas.integrations.google.keychain import CLIENT_ITEM, GRANT_ITEM, SEND_GRANT_ITEM, MemoryStore

NOW = 1_700_000_000_000
CLIENT = {"client_id": "123-abc.apps.googleusercontent.com", "client_secret": "secret-value-here"}
PAYLOAD = {
    "kind": "email.send",
    "to": ["friend@example.org"],
    "cc": [],
    "subject": "Hi",
    "body": "Hello from ATLAS.",
}


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_send_scope_exchange_accepts_only_gmail_send(monkeypatch: pytest.MonkeyPatch) -> None:
    client = oauth.Client.from_json(CLIENT)
    answer: dict[str, Any] = {
        "access_token": "a",
        "refresh_token": "r-send",
        "scope": " ".join(oauth.SEND_SCOPES),
    }
    monkeypatch.setattr(oauth, "_post", lambda url, form: answer if url == oauth.TOKEN_URL else {})
    grant = oauth.exchange(client, "code", "v", "http://127.0.0.1:1/", NOW, scopes=oauth.SEND_SCOPES)
    assert grant.scopes == oauth.SEND_SCOPES
    assert grant.refresh_token.startswith("r-")

    answer["scope"] = " ".join(oauth.SCOPES)
    with pytest.raises(oauth.OAuthError, match="scopes are wrong"):
        oauth.exchange(client, "code", "v", "http://127.0.0.1:1/", NOW, scopes=oauth.SEND_SCOPES)


def test_read_exchange_still_rejects_gmail_send(monkeypatch: pytest.MonkeyPatch) -> None:
    client = oauth.Client.from_json(CLIENT)
    posts: list[str] = []

    def fake_post(url: str, form: dict[str, str]) -> dict[str, Any]:
        posts.append(url)
        if url == oauth.TOKEN_URL:
            return {
                "access_token": "a",
                "refresh_token": "r",
                "scope": " ".join(oauth.SCOPES) + " " + oauth.SEND_SCOPES[0],
            }
        return {}

    monkeypatch.setattr(oauth, "_post", fake_post)
    with pytest.raises(oauth.OAuthError, match=r"extra: gmail\.send"):
        oauth.exchange(client, "code", "v", "http://127.0.0.1:1/", NOW)
    assert posts.count(oauth.REVOKE_URL) == 2


def test_rfc822_and_send_message_post(monkeypatch: pytest.MonkeyPatch) -> None:
    raw_bytes = api.rfc822_for_send(PAYLOAD)
    assert b"To: friend@example.org" in raw_bytes
    assert b"Hello from ATLAS." in raw_bytes
    calls: list[tuple[str, bytes | None]] = []

    def fake_request(url: str, token: str, *, data: bytes | None = None) -> dict[str, Any]:
        calls.append((url, data))
        assert token.startswith("access")
        assert data is not None and b'"raw"' in data
        return {"id": "aabbccddeeff"}

    monkeypatch.setattr(api, "_request_json", fake_request)
    assert api.send_message("access", PAYLOAD) == "aabbccddeeff"
    assert calls[0][0].endswith("/messages/send")


def test_gmail_sender_sends_and_handles_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryStore()
    store.put(CLIENT_ITEM, CLIENT)
    store.put(
        SEND_GRANT_ITEM,
        oauth.Grant("refresh-send", NOW, scopes=oauth.SEND_SCOPES).to_json(),
    )
    refreshes = {"n": 0}

    def fake_refresh(client: oauth.Client, grant: oauth.Grant, now: int) -> tuple[str, int]:
        refreshes["n"] += 1
        assert grant.scopes == oauth.SEND_SCOPES
        return "access-token", now + 3_000_000

    monkeypatch.setattr(oauth, "refresh", fake_refresh)
    monkeypatch.setattr(api, "send_message", lambda token, payload: "aabbccddeeff01")
    sender = GmailSender(store, clock_ms=lambda: NOW)
    out = run(sender.send(PAYLOAD))
    assert out == SendOutcome(True, None, "aabbccddeeff01")
    assert out.ok and out.remote_id == "aabbccddeeff01"
    assert sender.sent_ids == ["aabbccddeeff01"]
    assert refreshes["n"] == 1

    def expired(client: oauth.Client, grant: oauth.Grant, now: int) -> tuple[str, int]:
        raise oauth.GrantExpired("invalid_grant")

    monkeypatch.setattr(oauth, "refresh", expired)
    assert run(sender.send(PAYLOAD)).code == "GRANT_EXPIRED"


def test_gmail_sender_refuses_missing_or_wrong_grant() -> None:
    store = MemoryStore()
    sender = GmailSender(store, clock_ms=lambda: NOW)
    assert run(sender.send(PAYLOAD)).code == "GRANT_MISSING"
    store.put(CLIENT_ITEM, CLIENT)
    store.put(GRANT_ITEM, oauth.Grant("read-only", NOW).to_json())  # read grant is not enough
    assert run(sender.send(PAYLOAD)).code == "GRANT_MISSING"
    store.put(SEND_GRANT_ITEM, oauth.Grant("wrong", NOW, scopes=oauth.SCOPES).to_json())
    assert run(sender.send(PAYLOAD)).code == "GRANT_WRONG_SCOPES"


def test_authorize_send_cli_stores_send_grant(monkeypatch: pytest.MonkeyPatch) -> None:
    from atlas.integrations.google import __main__ as cli

    store = MemoryStore()
    store.put(CLIENT_ITEM, CLIENT)
    monkeypatch.setattr(cli, "webbrowser", type("W", (), {"open": staticmethod(lambda url: True)})())
    monkeypatch.setattr(
        oauth,
        "LoopbackReceiver",
        lambda state, **kw: type(
            "R",
            (),
            {
                "redirect_uri": "http://127.0.0.1:9/",
                "wait": staticmethod(lambda: "code"),
            },
        )(),
    )
    monkeypatch.setattr(
        oauth,
        "exchange",
        lambda *a, **k: oauth.Grant("send-refresh", NOW, scopes=oauth.SEND_SCOPES),
    )
    monkeypatch.setattr(oauth, "refresh", lambda *a, **k: ("tok", NOW + 1000))
    monkeypatch.setattr(api, "mailbox_address", lambda token: "owner@example.org")
    assert cli.authorize_send(store, open_browser=False) == 0
    saved = oauth.Grant.from_json(store.get(SEND_GRANT_ITEM) or {})
    assert saved.scopes == oauth.SEND_SCOPES
    assert saved.account == oauth.account_hash("owner@example.org")
    dumped = json.dumps(store.get(SEND_GRANT_ITEM))
    assert "send-refresh" in dumped and "owner@example.org" not in dumped
