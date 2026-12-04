"""Pair a new device and manage devices from the HUD (events.v1 1.10.0, proposal 2026-12-04-hud-pair-and-devices).

End to end against a real atlas-ui (TLS, real core for step-up), plus the pairing store, the CLI and the mock.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosed, InvalidStatus

from atlas.ui_server.__main__ import main as cli
from atlas.ui_server.devices import DeviceRegistry, PairingStore
from atlas.ui_server.mock import scenario as sc
from atlas.ui_server.mock.session import MOCK_PIN, FakeClock
from atlas.ui_server.mock.session import Session as MockSession
from atlas.ui_server.protocol import Contract, _sensitive_keys
from tests.ui_support import Stack, WsClient

Json = dict[str, Any]


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def device_id_of(cookie: str) -> str:
    return cookie.partition("=")[2].split(".")[0]


async def redeem(s: Stack, code: str) -> int:
    reply = await s.http("/api/pair", {"Origin": s.origin, "X-Atlas-Pairing-Code": code})
    return reply.status


async def create(s: Stack, client: WsClient, role: str = "remote", name: str | None = None) -> tuple[Json, Json]:
    """Step up, then pairing.create: (request.result, the pairing.code payload or {})."""
    token = await s.step_up(client)
    payload: Json = {"role": role, "step_up_token": token}
    if name is not None:
        payload["device_name"] = name
    result = await client.request("pairing.create", payload)
    if not result["ok"]:
        return result, {}
    return result, (await client.of_type("pairing.code"))["payload"]


# --- the whole flow ---------------------------------------------------------------------------------


def test_a_remote_device_pairs_a_named_device_and_hears_when_it_is_used() -> None:
    async def go() -> None:
        async with Stack() as s:
            owner_cookie = await s.pair("remote")
            owner = await s.ws(owner_cookie)
            result, ticket = await create(s, owner, "remote", "iPad")
            assert result == {"ref_seq": result["ref_seq"], "ok": True}
            assert ticket["role"] == "remote" and ticket["device_name"] == "iPad"
            assert ticket["code_id"].startswith("pc-")
            assert 0 < ticket["expires_at"] - s.server.pairing._wall() <= 600_000

            reply = await s.http("/api/pair", {"Origin": s.origin, "X-Atlas-Pairing-Code": ticket["pairing_code"]})
            assert reply.status == 200
            new_cookie = reply.cookie()
            redeemed = (await owner.of_type("pairing.redeemed"))["payload"]
            assert redeemed["code_id"] == ticket["code_id"]
            assert redeemed["device"]["device_id"] == device_id_of(new_cookie)
            assert redeemed["device"]["device_name"] == "iPad" and redeemed["device"]["role"] == "remote"
            assert redeemed["device"]["this_device"] is False

            ipad = await s.ws(new_cookie)
            assert ipad.frames[0]["payload"]["device"]["role"] == "remote"
            assert (await owner.request("device.list"))["ok"]
            listed = (await owner.of_type("devices.listed"))["payload"]["devices"]
            by_id = {d["device_id"]: d for d in listed}
            assert by_id[device_id_of(owner_cookie)]["this_device"] is True
            assert by_id[device_id_of(new_cookie)] == {
                "device_id": device_id_of(new_cookie),
                "role": "remote",
                "device_name": "iPad",
                "paired_at": by_id[device_id_of(new_cookie)]["paired_at"],
                "online": True,
                "this_device": False,
            }
            assert await redeem(s, ticket["pairing_code"]) == 401  # single use, like a CLI code

    run(go())


def test_a_kiosk_code_from_the_hud_pairs_a_view_only_device() -> None:
    async def go() -> None:
        async with Stack() as s:
            owner = await s.ws(await s.pair("remote"))
            _, ticket = await create(s, owner, "kiosk")
            assert "device_name" not in ticket
            reply = await s.http("/api/pair", {"Origin": s.origin, "X-Atlas-Pairing-Code": ticket["pairing_code"]})
            kiosk = await s.ws(reply.cookie())
            assert kiosk.frames[0]["payload"]["device"]["can_approve"] is False

    run(go())


# --- who may, and when ------------------------------------------------------------------------------


def test_the_kiosk_can_do_none_of_it() -> None:
    async def go() -> None:
        async with Stack() as s:
            kiosk = await s.ws(await s.pair("kiosk"))
            token = "t" * 32  # the kiosk can't get a real one: stepup.verify is refused too
            for type_, payload in (
                ("pairing.create", {"role": "remote", "step_up_token": token}),
                ("pairing.cancel", {"code_id": "pc-0011223344556677"}),
                ("device.list", {}),
                ("device.revoke", {"device_id": "dev-000000000000", "step_up_token": token}),
            ):
                result = await kiosk.request(type_, payload)
                assert (result["ok"], result["code"]) == (False, "FORBIDDEN_DEVICE"), type_
            assert "pairing.code" not in kiosk.types() and "devices.listed" not in kiosk.types()

    run(go())


def test_create_and_revoke_need_a_fresh_single_use_step_up() -> None:
    async def go() -> None:
        async with Stack() as s:
            owner = await s.ws(await s.pair("remote"))
            other = device_id_of(await s.pair("kiosk"))
            bogus = "b" * 32
            result = await owner.request("pairing.create", {"role": "remote", "step_up_token": bogus})
            assert result["code"] == "STEP_UP_REQUIRED"
            result = await owner.request("device.revoke", {"device_id": other, "step_up_token": bogus})
            assert result["code"] == "STEP_UP_REQUIRED"

            token = await s.step_up(owner)
            assert (await owner.request("pairing.create", {"role": "kiosk", "step_up_token": token}))["ok"]
            again = await owner.request("pairing.create", {"role": "kiosk", "step_up_token": token})
            assert again["code"] == "STEP_UP_REQUIRED"  # one PIN entry, one code
            reuse = await owner.request("device.revoke", {"device_id": other, "step_up_token": token})
            assert reuse["code"] == "STEP_UP_REQUIRED"
            assert s.server.registry.is_live(other)

    run(go())


def test_privacy_mode_refuses_create_and_list_but_not_cancel_or_revoke() -> None:
    async def go() -> None:
        async with Stack() as s:
            owner = await s.ws(await s.pair("remote"))
            other = device_id_of(await s.pair("kiosk"))
            _, ticket = await create(s, owner, "kiosk")
            assert (await owner.request("privacy.set", {"on": True}))["ok"]
            token = await s.step_up(owner)
            result = await owner.request("pairing.create", {"role": "remote", "step_up_token": token})
            assert (result["ok"], result["code"]) == (False, "PRIVACY_MODE")
            result = await owner.request("device.list")
            assert (result["ok"], result["code"]) == (False, "PRIVACY_MODE")

            assert (await owner.request("pairing.cancel", {"code_id": ticket["code_id"]}))["ok"]
            assert await redeem(s, ticket["pairing_code"]) == 401
            token = await s.step_up(owner)
            assert (await owner.request("device.revoke", {"device_id": other, "step_up_token": token}))["ok"]
            assert not s.server.registry.is_live(other)
            await asyncio.sleep(0.05)
            assert "devices.listed" not in owner.types()  # withheld while privacy mode is on

    run(go())


def test_three_codes_per_ten_minutes_per_device() -> None:
    async def go() -> None:
        async with Stack() as s:
            owner = await s.ws(await s.pair("remote"))
            for _ in range(3):
                assert (await create(s, owner, "kiosk"))[0]["ok"]
            result, _ = await create(s, owner, "kiosk")
            assert (result["ok"], result["code"]) == (False, "RATE_LIMITED")
            second = await s.ws(await s.pair("remote"))  # the limit is per device, not per server
            assert (await create(s, second, "kiosk"))[0]["ok"]

    run(go())


def test_a_full_registry_answers_device_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from atlas.ui_server import app as ui_app

    monkeypatch.setattr(ui_app, "MAX_DEVICES", 2)

    async def go() -> None:
        async with Stack() as s:
            owner = await s.ws(await s.pair("remote"))
            await s.pair("kiosk")
            result, _ = await create(s, owner, "kiosk")
            assert (result["ok"], result["code"]) == (False, "DEVICE_LIMIT")

    run(go())


# --- cancel and revoke ------------------------------------------------------------------------------


def test_cancel_works_only_on_your_own_waiting_code_with_one_answer_for_every_miss() -> None:
    async def go() -> None:
        async with Stack() as s:
            owner = await s.ws(await s.pair("remote"))
            second = await s.ws(await s.pair("remote"))
            _, mine = await create(s, owner, "kiosk")
            theirs = await second.request("pairing.cancel", {"code_id": mine["code_id"]})
            assert (theirs["ok"], theirs["code"]) == (False, "EXPIRED")
            assert (await owner.request("pairing.cancel", {"code_id": mine["code_id"]}))["ok"]
            twice = await owner.request("pairing.cancel", {"code_id": mine["code_id"]})
            assert (twice["ok"], twice["code"]) == (False, "EXPIRED")
            assert await redeem(s, mine["pairing_code"]) == 401

    run(go())


def test_revoke_closes_the_device_at_once_and_cancels_its_codes() -> None:
    async def go() -> None:
        async with Stack() as s:
            owner_cookie = await s.pair("remote")
            owner = await s.ws(owner_cookie)
            phone_cookie = await s.pair("remote")
            phone = await s.ws(phone_cookie)
            _, phone_code = await create(s, phone, "remote")  # the lost phone made a code first

            result = await owner.request(
                "device.revoke", {"device_id": device_id_of(owner_cookie), "step_up_token": await s.step_up(owner)}
            )
            assert (result["ok"], result["code"]) == (False, "FORBIDDEN_DEVICE")  # not yourself
            unknown = await owner.request(
                "device.revoke", {"device_id": "dev-000000000000", "step_up_token": await s.step_up(owner)}
            )
            assert (unknown["ok"], unknown["code"]) == (False, "UNKNOWN_DEVICE")

            token = await s.step_up(owner)
            assert (
                await owner.request("device.revoke", {"device_id": device_id_of(phone_cookie), "step_up_token": token})
            )["ok"]
            listed = (await owner.of_type("devices.listed"))["payload"]["devices"]
            assert [d["device_id"] for d in listed] == [device_id_of(owner_cookie)]
            with pytest.raises(ConnectionClosed):  # well before the 5 s revocation sweep
                async with asyncio.timeout(2):
                    while True:
                        await phone.conn.recv()
            with pytest.raises(InvalidStatus):
                await s.ws(phone_cookie, wait_snapshot=False)
            assert await redeem(s, phone_code["pairing_code"]) == 401  # its code died with it
            again = await owner.request(
                "device.revoke", {"device_id": device_id_of(phone_cookie), "step_up_token": await s.step_up(owner)}
            )
            assert again["code"] == "UNKNOWN_DEVICE"

    run(go())


# --- review fixes (security review of this branch) --------------------------------------------------


def test_a_device_revoked_from_the_cli_can_do_nothing_before_its_connection_closes() -> None:
    """F1: in the seconds before the revocation sweep closes it, a revoked phone (PIN known) could make a code that
    redeemed afterwards. Now every frame from it is refused, and such a code never redeems."""

    async def go() -> None:
        async with Stack() as s:
            phone_cookie = await s.pair("remote")
            phone = await s.ws(phone_cookie)
            assert s.server.registry.revoke(device_id_of(phone_cookie))  # the CLI path: only flips the flag
            result = await phone.request("stepup.verify", {"pin": "0000"})
            assert (result["ok"], result["code"]) == (False, "FORBIDDEN_DEVICE")
            result = await phone.request("pairing.create", {"role": "remote", "step_up_token": "t" * 32})
            assert (result["ok"], result["code"]) == (False, "FORBIDDEN_DEVICE")
            assert s.server.pairing.waiting() == 0

    run(go())


def test_a_code_from_a_device_revoked_since_never_redeems() -> None:
    """F1: a code made just before a revoke that skipped ``cancel_by`` (another process's write, a race)."""

    async def go() -> None:
        async with Stack() as s:
            phone_cookie = await s.pair("remote")
            phone = await s.ws(phone_cookie)
            _, ticket = await create(s, phone, "remote")
            assert s.server.registry.revoke(device_id_of(phone_cookie))  # flag only, the code is still waiting
            assert await redeem(s, ticket["pairing_code"]) == 401
            assert sum(1 for _, revoked in s.server.registry.list() if not revoked) == 0

    run(go())


def test_revoking_closes_every_connection_of_the_device_together() -> None:
    async def go() -> None:
        async with Stack() as s:
            owner = await s.ws(await s.pair("remote"))
            phone_cookie = await s.pair("remote")
            tabs = [await s.ws(phone_cookie), await s.ws(phone_cookie)]
            token = await s.step_up(owner)
            assert (
                await owner.request("device.revoke", {"device_id": device_id_of(phone_cookie), "step_up_token": token})
            )["ok"]
            for tab in tabs:
                with pytest.raises(ConnectionClosed):
                    async with asyncio.timeout(2):
                        while True:
                            await tab.conn.recv()

    run(go())


def test_a_device_name_loses_control_characters(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """F2: the name ends up in the admin's terminal (``devices``): no escape sequences."""
    store = PairingStore(tmp_path)
    ticket = store.issue("remote", by="dev-aaaaaaaaaaaa", name="\x1b]0;pwned\x07iPad\x1b[2J\n")
    assert ticket.name == "]0;pwnediPad[2J"
    registry = DeviceRegistry(tmp_path, b"k" * 32)
    registry.add("remote", "Old\x1b[31mname")  # a name stored before this fix
    assert cli(["devices", "--state-dir", str(tmp_path)]) == 0
    assert "\x1b" not in capsys.readouterr().out


def test_waiting_codes_count_against_the_device_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    """F3: with room for one more device, a second code would be used up by a full registry."""
    from atlas.ui_server import app as ui_app

    monkeypatch.setattr(ui_app, "MAX_DEVICES", 2)

    async def go() -> None:
        async with Stack() as s:
            owner = await s.ws(await s.pair("remote"))
            assert (await create(s, owner, "kiosk"))[0]["ok"]
            result, _ = await create(s, owner, "kiosk")
            assert (result["ok"], result["code"]) == (False, "DEVICE_LIMIT")

    run(go())


# --- never logged -----------------------------------------------------------------------------------


def test_the_code_and_the_name_are_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    async def go() -> tuple[str, str]:
        async with Stack() as s:
            owner = await s.ws(await s.pair("remote"))
            _, ticket = await create(s, owner, "remote", "Grandma's tablet")
            await redeem(s, ticket["pairing_code"])
            await owner.of_type("pairing.redeemed")
            assert (await owner.request("device.list"))["ok"]
            await owner.of_type("devices.listed")
            return ticket["pairing_code"], ticket["code_id"]

    code, code_id = run(go())
    # atlas-ui's loggers only: the test's own websockets *client* logs the raw frames it receives at DEBUG.
    server_log = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("atlas."))
    assert code not in server_log and code.replace("-", "") not in server_log
    assert "Grandma" not in server_log
    assert code_id in server_log  # ids are what we log instead


def test_new_fields_are_sensitive_in_the_contract() -> None:
    assert {"pairing_code", "device_name", "step_up_token"} <= Contract.load().sensitive_keys
    assert "code" not in Contract.load().sensitive_keys  # error codes stay readable in logs
    assert "label" not in Contract.load().sensitive_keys


def test_a_sensitive_definition_is_redacted_through_a_ref() -> None:
    """A property that only points at a sensitive definition is still redacted (found building this feature)."""
    defs = {
        "Secret": {"type": "string", "x-atlas-sensitive": True},
        "Msg": {"type": "object", "properties": {"shh": {"$ref": "#/$defs/Secret"}, "open": {"type": "string"}}},
    }
    keys = set(_sensitive_keys({"$defs": defs}, defs=defs))
    assert keys == {"shh"}


# --- the store and the CLI --------------------------------------------------------------------------


def test_store_keeps_id_name_and_creator_but_never_the_code(tmp_path: Path) -> None:
    store = PairingStore(tmp_path)
    ticket = store.issue("remote", by="dev-aaaaaaaaaaaa", name="iPad")
    raw = (tmp_path / "pairing.json").read_text()
    assert ticket.code not in raw and ticket.code.replace("-", "") not in raw
    assert ticket.code_id in raw and "iPad" in raw
    assert not store.cancel(ticket.code_id, "dev-bbbbbbbbbbbb")  # someone else's
    used = store.redeem_entry(ticket.code)
    assert used is not None
    assert (used.role, used.name, used.code_id, used.by) == ("remote", "iPad", ticket.code_id, "dev-aaaaaaaaaaaa")


def test_codes_written_before_ids_existed_still_redeem(tmp_path: Path) -> None:
    store = PairingStore(tmp_path)
    code = store.create("kiosk")
    data = json.loads((tmp_path / "pairing.json").read_text())
    for entry in data["codes"]:
        entry.pop("id")
    (tmp_path / "pairing.json").write_text(json.dumps(data))
    used = PairingStore(tmp_path).redeem_entry(code)
    assert used is not None and (used.role, used.code_id, used.by, used.name) == ("kiosk", None, None, "")


def test_cli_revoke_also_cancels_the_devices_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    device, _ = DeviceRegistry(tmp_path, b"k" * 32).add("remote", "Phone")
    store = PairingStore(tmp_path)
    theirs = store.issue("remote", by=device.device_id)
    cli_code = store.create("kiosk")
    assert cli(["revoke", device.device_id, "--state-dir", str(tmp_path)]) == 0
    assert "1 waiting pairing code(s) cancelled" in capsys.readouterr().out
    assert store.redeem(theirs.code) is None
    assert store.redeem(cli_code) == "kiosk"  # other codes are untouched


# --- the mock behaves the same way ------------------------------------------------------------------


def test_mock_pairs_lists_and_revokes() -> None:
    async def go() -> None:
        frames: list[Json] = []

        async def collect(raw: str) -> None:
            frames.append(json.loads(raw))

        mock = MockSession(collect, clock=FakeClock(1_763_279_000_000))
        mock.apply_setup(sc.load(sc.BASELINE))
        await mock.snapshot()
        seq = iter(range(1, 100))

        async def send(type_: str, payload: Json) -> list[Json]:
            start = len(frames)
            await mock.handle_raw(json.dumps({"v": 1, "type": type_, "seq": next(seq), "ts": 0, "payload": payload}))
            await mock.drain()
            return frames[start:]

        def result(out: list[Json]) -> Json:
            return next(f["payload"] for f in out if f["type"] == "request.result")

        def granted(out: list[Json]) -> str:
            return str(next(f for f in out if f["type"] == "stepup.granted")["payload"]["token"])

        listed = await send("device.list", {})
        devices = next(f for f in listed if f["type"] == "devices.listed")["payload"]["devices"]
        assert [d["this_device"] for d in devices].count(True) == 1

        token = granted(await send("stepup.verify", {"pin": MOCK_PIN}))
        out = await send("pairing.create", {"role": "remote", "device_name": "iPad", "step_up_token": token})
        assert [f["type"] for f in out if f["type"] != "request.result"] == ["pairing.code", "pairing.redeemed"]
        new_device = out[-1]["payload"]["device"]
        assert new_device["device_name"] == "iPad"

        mine = next(d for d in devices if d["this_device"])["device_id"]
        token = granted(await send("stepup.verify", {"pin": MOCK_PIN}))
        assert result(await send("device.revoke", {"device_id": mine, "step_up_token": token}))["code"] == (
            "FORBIDDEN_DEVICE"
        )
        token = granted(await send("stepup.verify", {"pin": MOCK_PIN}))
        out = await send("device.revoke", {"device_id": new_device["device_id"], "step_up_token": token})
        assert result(out)["ok"]
        after = next(f for f in out if f["type"] == "devices.listed")["payload"]["devices"]
        assert new_device["device_id"] not in [d["device_id"] for d in after]

    run(go())
