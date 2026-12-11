"""health.sock reauth finish (services.md 1.13.0 / events.v1 1.13.0)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest

from atlas.integrations.health.__main__ import _client_json
from atlas.integrations.health.server import HealthServer, valid_redirect_uri
from atlas.uipeer import UI_PEER


class _UiPeer:
    def identify(self, _sock: object) -> object:
        return UI_PEER


def _run(coro: object) -> object:
    return asyncio.run(coro)  # type: ignore[arg-type]


def test_reauth_start_builds_consent_url() -> None:
    clients = {"withings": {"client_id": "cid", "client_secret": "sec"}}
    stored: dict[str, str] = {}

    server = HealthServer(
        _UiPeer(),  # type: ignore[arg-type]
        client_for=lambda v: clients.get(v),
        store_refresh=lambda v, t: stored.__setitem__(v, t),
        connected={"withings": False, "oura": False},
        redirect_uri="http://127.0.0.1:8766/health/callback",
        clock_ms=lambda: 1_000,
    )
    reply = json.loads(_run(server.dispatch(b'{"op":"reauth.start","vendor":"withings"}\n')).decode())
    assert reply["ok"] is True
    assert reply["consent_url"].startswith("https://account.withings.com/oauth2_user/authorize2?")
    assert "client_id=cid" in reply["consent_url"]


def test_reauth_finish_exchanges_and_stores() -> None:
    clients = {"oura": {"client_id": "cid", "client_secret": "sec"}}
    stored: dict[str, str] = {}

    server = HealthServer(
        _UiPeer(),  # type: ignore[arg-type]
        client_for=lambda v: clients.get(v),
        store_refresh=lambda v, t: stored.__setitem__(v, t),
        connected={"withings": False, "oura": False},
        redirect_uri="http://127.0.0.1:8766/health/callback",
        clock_ms=lambda: 1_000,
    )
    start = json.loads(_run(server.dispatch(b'{"op":"reauth.start","vendor":"oura"}\n')).decode())
    assert start["ok"] is True
    state = parse_qs(urlsplit(start["consent_url"]).query)["state"][0]
    redirect = f"http://127.0.0.1:8766/health/callback?state={state}&code=auth-code"

    def fake_exchange(client_id: str, client_secret: str, code: str, redirect_uri: str) -> dict[str, str]:
        assert code == "auth-code"
        return {"access_token": "a", "refresh_token": "new-refresh"}

    with patch("atlas.integrations.health.server.exchange_oura_code", side_effect=fake_exchange):
        finish = json.loads(
            _run(
                server.dispatch(
                    json.dumps(
                        {
                            "op": "reauth.finish",
                            "vendor": "oura",
                            "flow_id": start["flow_id"],
                            "redirect_url": redirect,
                        }
                    ).encode()
                    + b"\n"
                )
            ).decode()
        )
    assert finish["ok"] is True
    assert stored["oura"] == "new-refresh"


# --- per-vendor redirect_uri (Withings refuses localhost and IP callbacks) -----------------------------------------


def test_vendor_redirect_uri_is_used_for_consent_and_exchange() -> None:
    callback = "https://example.org/atlas/withings"
    clients = {"withings": {"client_id": "cid", "client_secret": "sec", "redirect_uri": callback}}
    stored: dict[str, str] = {}
    server = HealthServer(
        _UiPeer(),  # type: ignore[arg-type]
        client_for=lambda v: clients.get(v),
        store_refresh=lambda v, t: stored.__setitem__(v, t),
        connected={"withings": False, "oura": False},
        redirect_uri="http://127.0.0.1:8766/health/callback",
        clock_ms=lambda: 1_000,
    )
    start = json.loads(_run(server.dispatch(b'{"op":"reauth.start","vendor":"withings"}\n')).decode())
    query = parse_qs(urlsplit(start["consent_url"]).query)
    assert query["redirect_uri"] == [callback]
    seen: list[str] = []

    def fake_exchange(client_id: str, client_secret: str, code: str, redirect_uri: str) -> dict[str, str]:
        seen.append(redirect_uri)
        return {"access_token": "a", "refresh_token": "new-refresh"}

    finish_req = {
        "op": "reauth.finish",
        "vendor": "withings",
        "flow_id": start["flow_id"],
        "redirect_url": f"{callback}?code=auth-code&state={query['state'][0]}",
    }
    with patch("atlas.integrations.health.server.exchange_withings_code", side_effect=fake_exchange):
        finish = json.loads(_run(server.dispatch(json.dumps(finish_req).encode() + b"\n")).decode())
    assert finish["ok"] is True
    assert seen == [callback]
    assert stored["withings"] == "new-refresh"


def test_oura_keeps_the_default_when_its_client_has_none() -> None:
    clients = {"oura": {"client_id": "cid", "client_secret": "sec"}}
    server = HealthServer(
        _UiPeer(),  # type: ignore[arg-type]
        client_for=lambda v: clients.get(v),
        store_refresh=lambda v, t: None,
        connected={"withings": False, "oura": False},
        redirect_uri="http://127.0.0.1:8766/health/callback",
        clock_ms=lambda: 1_000,
    )
    start = json.loads(_run(server.dispatch(b'{"op":"reauth.start","vendor":"oura"}\n')).decode())
    assert parse_qs(urlsplit(start["consent_url"]).query)["redirect_uri"] == ["http://127.0.0.1:8766/health/callback"]


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("https://example.org/cb", True),
        ("http://example.org:8080/cb?x=1", True),
        ("example.org/cb", False),
        ("javascript:alert(1)", False),
        ("https:///cb", False),
        ("https://example.org/cb#frag", False),
        ("https://example.org/c b", False),
        ("https://example.org/" + "a" * 2048, False),
        (42, False),
    ],
)
def test_valid_redirect_uri(value: object, ok: bool) -> None:
    assert valid_redirect_uri(value) is ok


def test_client_json_reads_an_optional_redirect_uri(tmp_path: Path) -> None:
    (tmp_path / "withings-oauth-client").write_text(
        '{"client_id":"cid","client_secret":"sec","redirect_uri":"https://example.org/cb"}'
    )
    (tmp_path / "oura-oauth-client").write_text('{"client_id":"cid","client_secret":"sec","redirect_uri":"nope"}')
    assert _client_json(tmp_path, "withings-oauth-client") == {
        "client_id": "cid",
        "client_secret": "sec",
        "redirect_uri": "https://example.org/cb",
    }
    assert _client_json(tmp_path, "oura-oauth-client") == {"client_id": "cid", "client_secret": "sec"}
