"""Google reconnect from the HUD (events.v1 1.8.0, services.md 1.8.0; proposal 2026-11-30-google-reauth).

No network: Google's endpoints are replaced. Every value is fake (CLAUDE.md)."""

# ruff: noqa: S105 - fake tokens and codes

from __future__ import annotations

import asyncio
import json
import logging
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from atlas.audit.peercred import PeerCredentialError
from atlas.core.control import _Refuse, check_alert
from atlas.integrations.google import api, oauth
from atlas.integrations.google.keychain import CLIENT_ITEM, GRANT_ITEM, MemoryStore
from atlas.integrations.google.reader import GoogleReader
from atlas.integrations.google.reauth import FLOW_TTL_MS, MAX_STARTS, GoogleServer, ReauthFlows, Refused
from atlas.ui_server.protocol import Contract
from tests.test_ui_session import FakeBackend, Rig

T0 = 1_795_900_000_000
CLIENT = {"client_id": "123-abc.apps.googleusercontent.com", "client_secret": "fake-secret-000"}
OWNER = "owner@example.com"
CONSENT = re.compile(r"^https://accounts\.google\.com/o/oauth2/v2/auth\?")
Json = dict[str, Any]


class FakeGoogle:
    """oauth.exchange / refresh / revoke and api.mailbox_address, in memory."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, address: str = OWNER) -> None:
        self.address = address
        self.exchanged: list[tuple[str, str, str]] = []
        self.revoked: list[str] = []
        self.fail_exchange = False
        self.n = 0
        monkeypatch.setattr(oauth, "exchange", self.exchange)
        monkeypatch.setattr(oauth, "refresh", self.refresh)
        monkeypatch.setattr(oauth, "revoke", self.revoked.append)
        monkeypatch.setattr(api, "mailbox_address", lambda token: self.address)

    def exchange(self, client: oauth.Client, code: str, verifier: str, redirect_uri: str, now: int) -> oauth.Grant:
        if self.fail_exchange:
            raise oauth.OAuthError("token: HTTP 400 invalid_grant")
        self.exchanged.append((code, verifier, redirect_uri))
        self.n += 1
        return oauth.Grant(f"fake-refresh-{self.n}", now)

    def refresh(self, client: oauth.Client, grant: oauth.Grant, now: int) -> tuple[str, int]:
        return "fake-access", now + 3_000_000


class Rigged:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, listen: bool = False, address: str = OWNER) -> None:
        self.store = MemoryStore()
        self.store.put(CLIENT_ITEM, CLIENT)
        self.now = [T0]
        self.google = FakeGoogle(monkeypatch, address)
        self.granted: list[oauth.Grant] = []
        self.flows = ReauthFlows(self.store, on_granted=self.on_granted, listen=listen, clock=lambda: self.now[0])

    async def on_granted(self, grant: oauth.Grant) -> None:
        self.granted.append(grant)


def redirect_for(start: Json, *, code: str = "fake-code-0123456789", state: str | None = None) -> str:
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(start["consent_url"]).query)
    redirect = query["redirect_uri"][0]
    st = state if state is not None else query["state"][0]
    return f"{redirect}?state={urllib.parse.quote(st)}&code={code}&scope=x"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# --- the flow ------------------------------------------------------------------------------------------------


def test_paste_finish_stores_a_pinned_grant_and_republishes(monkeypatch: pytest.MonkeyPatch) -> None:
    r = Rigged(monkeypatch)

    async def go() -> None:
        start = await r.flows.start()
        assert CONSENT.match(start["consent_url"]) and start["auto"] is False
        assert start["expires_at"] == T0 + FLOW_TTL_MS
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(start["consent_url"]).query)
        assert q["scope"] == [" ".join(oauth.SCOPES)] and q["code_challenge_method"] == ["S256"]
        assert urllib.parse.urlsplit(q["redirect_uri"][0]).hostname == "127.0.0.1"
        done = await r.flows.finish(start["flow_id"], redirect_for(start))
        assert done == {"expires_at": T0 + oauth.GRANT_TTL_MS}
        code, verifier, redirect = r.google.exchanged[0]
        assert code == "fake-code-0123456789" and redirect == q["redirect_uri"][0]
        assert len(verifier) >= 43  # PKCE verifier stayed here; Google only ever saw its challenge
        stored = oauth.Grant.from_json(r.store.get(GRANT_ITEM) or {})
        assert stored.account == oauth.account_hash(OWNER) and stored.refresh_token == "fake-refresh-1"
        assert OWNER not in json.dumps(r.store.get(GRANT_ITEM))  # only the hash is kept
        assert r.flows._refresh is not None
        await r.flows._refresh  # the panels are read after the answer
        assert r.granted == [stored]
        assert r.flows.status(start["flow_id"]) == {"state": "done", "expires_at": T0 + oauth.GRANT_TTL_MS}
        with pytest.raises(Refused) as again:  # single use
            await r.flows.finish(start["flow_id"], redirect_for(start))
        assert again.value.code == "UNKNOWN_FLOW"

    run(go())


@pytest.mark.parametrize(
    "mangle",
    [
        lambda u: u.replace("http://", "https://"),
        lambda u: u.replace("127.0.0.1", "localhost"),
        lambda u: u.replace("127.0.0.1", "evil.example.com"),
        lambda u: re.sub(r":\d+/", ":1/", u),
        lambda u: u.replace("/?", "/x?"),
        lambda u: "not a url",
        lambda u: u + "&x=" + "y" * 3000,
    ],
)
def test_an_address_that_isnt_this_flows_redirect_is_refused_and_the_flow_stays_open(
    monkeypatch: pytest.MonkeyPatch, mangle: Any
) -> None:
    r = Rigged(monkeypatch)

    async def go() -> None:
        start = await r.flows.start()
        with pytest.raises(Refused) as bad:
            await r.flows.finish(start["flow_id"], mangle(redirect_for(start)))
        assert bad.value.code == "REAUTH_INVALID"
        assert r.google.exchanged == []
        await r.flows.finish(start["flow_id"], redirect_for(start))  # the right one still works

    run(go())


def test_wrong_state_missing_code_and_declined(monkeypatch: pytest.MonkeyPatch) -> None:
    r = Rigged(monkeypatch)

    async def go() -> None:
        start = await r.flows.start()
        for url in (redirect_for(start, state="other-state"), redirect_for(start, code="")):
            with pytest.raises(Refused) as bad:
                await r.flows.finish(start["flow_id"], url)
            assert bad.value.code == "REAUTH_INVALID"
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(start["consent_url"]).query)
        declined = f"{q['redirect_uri'][0]}?state={q['state'][0]}&error=access_denied"
        with pytest.raises(Refused):
            await r.flows.finish(start["flow_id"], declined)
        assert r.flows.status(start["flow_id"]) == {"state": "failed", "code": "REAUTH_INVALID"}
        assert r.google.exchanged == []

    run(go())


def test_expiry_replacement_cancel_and_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    r = Rigged(monkeypatch)

    async def go() -> None:
        first = await r.flows.start()
        second = await r.flows.start()  # replaces the first
        with pytest.raises(Refused) as gone:
            await r.flows.finish(first["flow_id"], redirect_for(first))
        assert gone.value.code == "UNKNOWN_FLOW"
        r.now[0] += FLOW_TTL_MS
        with pytest.raises(Refused) as late:
            await r.flows.finish(second["flow_id"], redirect_for(second))
        assert late.value.code == "EXPIRED"
        third = await r.flows.start()
        r.flows.cancel(third["flow_id"])
        with pytest.raises(Refused):
            await r.flows.finish(third["flow_id"], redirect_for(third))
        assert r.google.exchanged == []
        for _ in range(MAX_STARTS - 1):  # the window moved past the first two with the clock
            await r.flows.start()
        with pytest.raises(Refused) as limited:
            await r.flows.start()
        assert limited.value.code == "RATE_LIMITED"

    run(go())


def test_a_different_account_is_revoked_and_nothing_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    r = Rigged(monkeypatch, address="intruder@example.org")
    old = oauth.Grant("fake-refresh-old", T0 - 1000, oauth.account_hash(OWNER))
    r.store.put(GRANT_ITEM, old.to_json())

    async def go() -> None:
        start = await r.flows.start()
        with pytest.raises(Refused) as changed:
            await r.flows.finish(start["flow_id"], redirect_for(start))
        assert changed.value.code == "ACCOUNT_CHANGED"
        assert r.google.revoked == ["fake-refresh-1"]  # the new grant, never the old one
        assert oauth.Grant.from_json(r.store.get(GRANT_ITEM) or {}) == old
        assert r.granted == []

    run(go())


def test_a_grant_from_before_pinning_records_the_account_on_first_renewal(monkeypatch: pytest.MonkeyPatch) -> None:
    r = Rigged(monkeypatch)
    r.store.put(GRANT_ITEM, oauth.Grant("fake-refresh-old", T0 - 1000).to_json())

    async def go() -> None:
        start = await r.flows.start()
        await r.flows.finish(start["flow_id"], redirect_for(start))
        assert oauth.Grant.from_json(r.store.get(GRANT_ITEM) or {}).account == oauth.account_hash(OWNER)

    run(go())


def test_google_refusing_and_no_client(monkeypatch: pytest.MonkeyPatch) -> None:
    r = Rigged(monkeypatch)
    r.google.fail_exchange = True

    async def go() -> None:
        start = await r.flows.start()
        with pytest.raises(Refused) as refused:
            await r.flows.finish(start["flow_id"], redirect_for(start))
        assert refused.value.code == "GOOGLE_REFUSED"
        assert r.store.get(GRANT_ITEM) is None
        r.store.delete(CLIENT_ITEM)
        with pytest.raises(Refused) as missing:
            await r.flows.start()
        assert missing.value.code == "NOT_AVAILABLE"

    run(go())


def test_nothing_secret_is_logged(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    r = Rigged(monkeypatch)

    async def go() -> None:
        start = await r.flows.start()
        url = redirect_for(start)
        with pytest.raises(Refused):
            await r.flows.finish(start["flow_id"], redirect_for(start, state="wrong"))
        await r.flows.finish(start["flow_id"], url)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(start["consent_url"]).query)["state"][0]
        for secret in ("fake-code-0123456789", state, "fake-refresh-1", OWNER, "fake-secret-000", url):
            assert secret not in caplog.text

    run(go())


def test_the_same_machine_finishes_through_the_loopback_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    r = Rigged(monkeypatch, listen=True)

    async def go() -> None:
        start = await r.flows.start()
        assert start["auto"] is True

        def browser() -> bytes:
            with urllib.request.urlopen(redirect_for(start), timeout=5) as resp:  # noqa: S310 - loopback test
                return bytes(resp.read())

        page = await asyncio.to_thread(browser)
        assert b"reconnected" in page
        for _ in range(100):
            if r.flows.status(start["flow_id"])["state"] == "done":
                break
            await asyncio.sleep(0.02)
        assert r.flows.status(start["flow_id"])["state"] == "done"
        assert len(r.granted) == 1

    run(go())


# --- google.sock -----------------------------------------------------------------------------------------------


class Peer:
    def __init__(self, name: str) -> None:
        self.name = name

    def identify(self, sock: Any) -> str:
        if self.name != "atlas-ui":
            raise PeerCredentialError("not atlas-ui")
        return self.name


def test_google_sock_ops_and_peer_check(monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil
    import tempfile

    from atlas.integrations.google.link import GoogleClient

    r = Rigged(monkeypatch)
    tmp_path = Path(tempfile.mkdtemp(prefix="atlas-g-", dir="/tmp"))  # AF_UNIX paths are short on macOS

    async def go() -> None:
        server = GoogleServer(r.flows, Peer("atlas-ui"))
        path = tmp_path / "google.sock"
        await server.start(path)
        client = GoogleClient(path)
        assert (await client.call("ping"))[0] is None
        code, _, start = await client.call("reauth.start")
        assert code is None and CONSENT.match(start["consent_url"])
        assert (await client.call("reauth.status", flow_id=start["flow_id"]))[2]["state"] == "consent"
        bad = await client.call("reauth.finish", flow_id=start["flow_id"], redirect_url="http://127.0.0.1:1/")
        assert bad[0] == "REAUTH_INVALID"
        code, _, done = await client.call("reauth.finish", flow_id=start["flow_id"], redirect_url=redirect_for(start))
        assert code is None and done["expires_at"] == T0 + oauth.GRANT_TTL_MS
        assert (await client.call("reauth.bogus"))[0] == "INVALID_MESSAGE"
        assert (await client.call("reauth.finish", flow_id=7, redirect_url="x"))[0] == "INVALID_MESSAGE"
        await server.stop()
        intruder = GoogleServer(r.flows, Peer("atlas-discord"))
        await intruder.start(path)
        assert (await GoogleClient(path).call("reauth.start"))[0] == "NOT_AVAILABLE"  # connection refused
        await intruder.stop()

    try:
        run(go())
    finally:
        shutil.rmtree(tmp_path, ignore_errors=True)


# --- the reminder ------------------------------------------------------------------------------------------------


def test_the_reminder_is_raised_once_when_expiring_and_once_when_expired() -> None:
    store = MemoryStore()
    store.put(CLIENT_ITEM, CLIENT)
    store.put(GRANT_ITEM, oauth.Grant("fake-refresh", T0).to_json())
    now = [T0]
    alerts: list[Json] = []

    async def nothing(_: Any) -> None:
        return None

    async def alert(a: Json) -> None:
        alerts.append(check_alert("atlas-google", a))

    reader = GoogleReader(store, nothing, nothing, clock=lambda: now[0], publish_alert=alert)
    reader._load()

    async def go() -> None:
        await reader.reauth_alert()
        assert alerts == []
        now[0] = T0 + oauth.GRANT_TTL_MS - 3600_000
        await reader.reauth_alert()
        await reader.reauth_alert()
        now[0] = T0 + oauth.GRANT_TTL_MS
        await reader.reauth_alert()
        await reader.reauth_alert()

    run(go())
    assert [a["code"] for a in alerts] == ["GOOGLE_REAUTH_DUE", "GOOGLE_REAUTH_DUE"]
    assert len({a["alert_id"] for a in alerts}) == 2
    contract = Contract.load()
    for a in alerts:
        contract.validate("server", {"v": 1, "type": "alert", "seq": 0, "ts": T0, "payload": a})


def test_only_atlas_google_may_raise_only_its_alert() -> None:
    ok = {"alert_id": "google-reauth-1-expiring", "level": "warn", "code": "GOOGLE_REAUTH_DUE", "message": "m"}
    assert check_alert("atlas-google", ok) == ok
    for peer, payload in (
        ("atlas-discord", ok),
        ("atlas-google", {**ok, "code": "KILLSWITCH"}),
        ("atlas-google", {**ok, "alert_id": "bad id"}),
        ("atlas-google", {**ok, "message": "x" * 201}),
        ("atlas-google", {**ok, "extra": 1}),
    ):
        with pytest.raises(_Refuse):
            check_alert(peer, payload)


# --- atlas-ui session ----------------------------------------------------------------------------------------------


class ReauthBackend(FakeBackend):
    def __init__(self) -> None:
        super().__init__()
        self.google: list[tuple[str, Json]] = []
        self.consent_url = "https://accounts.google.com/o/oauth2/v2/auth?client_id=x&state=s"
        self.auto = False
        self.status: Json = {"state": "consent", "expires_at": T0 + FLOW_TTL_MS}

    async def google_reauth(self, op: str, **fields: Any) -> tuple[str | None, str | None, Json]:
        self.google.append((op, fields))
        if op == "reauth.start":
            reply = {"flow_id": "gr-0001", "consent_url": self.consent_url, "expires_at": T0 + FLOW_TTL_MS}
            return None, None, {"ok": True, **reply, "auto": self.auto}
        if op == "reauth.finish":
            return None, None, {"ok": True, "expires_at": T0 + oauth.GRANT_TTL_MS}
        if op == "reauth.status":
            return None, None, {"ok": True, **self.status}
        return None, None, {"ok": True}


def reauth_rig(role: str = "remote") -> Rig:
    rig = Rig(role)
    rig.backend = ReauthBackend()
    rig.session._backend = rig.backend
    return rig


def results(rig: Rig) -> list[Json]:
    return [f["payload"] for f in rig.frames if f["type"] == "request.result"]


def test_session_start_finish_with_pin_and_the_rules() -> None:
    async def go() -> None:
        rig = reauth_rig()
        backend: ReauthBackend = rig.backend  # type: ignore[assignment]
        await rig.client(1, "google.reauth", {"step": "start"})
        state = [f["payload"] for f in rig.frames if f["type"] == "google.reauth.state"]
        assert state == [
            {"flow_id": "gr-0001", "state": "consent", "consent_url": backend.consent_url, "expires_at": T0 + 600000}
        ]
        url = "http://127.0.0.1:50000/?state=s&code=fake-code"
        await rig.client(
            2, "google.reauth", {"step": "finish", "flow_id": "gr-0001", "redirect_url": url, "step_up_token": "x" * 32}
        )
        assert results(rig)[-1] == {
            "ref_seq": 2,
            "ok": False,
            "code": "STEP_UP_REQUIRED",
            "message": "Enter your PIN to reconnect Google",
        }
        assert [op for op, _ in backend.google] == ["reauth.start"]  # the address never left without a PIN
        await rig.client(3, "stepup.verify", {"pin": "1234"})
        token = next(f["payload"]["token"] for f in rig.frames if f["type"] == "stepup.granted")
        finish = {"step": "finish", "flow_id": "gr-0001", "redirect_url": url, "step_up_token": token}
        await rig.client(4, "google.reauth", finish)
        assert results(rig)[-1]["ok"] is True
        assert backend.google[-1] == ("reauth.finish", {"flow_id": "gr-0001", "redirect_url": url})  # no token
        assert ("stepup.consume", {"token": token}) in backend.calls
        assert rig.frames[-1]["type"] == "google.reauth.state" and rig.frames[-1]["payload"]["state"] == "done"
        await rig.client(5, "google.reauth", {**finish})
        assert results(rig)[-1]["code"] == "STEP_UP_REQUIRED"  # one PIN, one finish

    asyncio.run(go())


def test_session_refuses_the_kiosk_a_foreign_consent_url_and_too_many_starts() -> None:
    async def go() -> None:
        kiosk = reauth_rig("kiosk")
        await kiosk.client(1, "google.reauth", {"step": "start"})
        assert results(kiosk)[-1]["code"] == "FORBIDDEN_DEVICE"
        assert kiosk.backend.google == []  # type: ignore[attr-defined]
        rig = reauth_rig()
        backend: ReauthBackend = rig.backend  # type: ignore[assignment]
        backend.consent_url = "https://evil.example.com/o/oauth2/v2/auth?x=1"
        await rig.client(1, "google.reauth", {"step": "start"})
        assert results(rig)[-1]["code"] == "NOT_AVAILABLE"
        assert "google.reauth.state" not in rig.types()
        backend.consent_url = "https://accounts.google.com/o/oauth2/v2/auth?client_id=x"
        for seq in range(2, 6):
            await rig.client(seq, "google.reauth", {"step": "start"})
        await rig.client(6, "google.reauth", {"step": "start"})
        assert results(rig)[-1]["code"] == "RATE_LIMITED"

    asyncio.run(go())


def test_session_tells_the_device_when_the_same_machine_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    import atlas.ui_server.session as session_mod

    monkeypatch.setattr(session_mod, "REAUTH_POLL_S", 0.01)

    async def go() -> None:
        rig = reauth_rig()
        backend: ReauthBackend = rig.backend  # type: ignore[assignment]
        backend.auto = True
        await rig.client(1, "google.reauth", {"step": "start"})
        await asyncio.sleep(0.05)
        assert [f["payload"]["state"] for f in rig.frames if f["type"] == "google.reauth.state"] == ["consent"]
        backend.status = {"state": "done", "expires_at": T0 + oauth.GRANT_TTL_MS}
        await asyncio.sleep(0.05)
        states = [f["payload"] for f in rig.frames if f["type"] == "google.reauth.state"]
        assert states[-1] == {"flow_id": "gr-0001", "state": "done", "expires_at": T0 + oauth.GRANT_TTL_MS}
        polls = sum(1 for op, _ in backend.google if op == "reauth.status")
        await asyncio.sleep(0.05)
        assert sum(1 for op, _ in backend.google if op == "reauth.status") == polls  # stopped
        await rig.session.closed()

    asyncio.run(go())
