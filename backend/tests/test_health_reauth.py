"""health.sock reauth finish (services.md 1.13.0 / events.v1 1.13.0)."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from atlas.integrations.health.server import HealthServer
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
