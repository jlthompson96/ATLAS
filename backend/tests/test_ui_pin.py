"""HUD spoken pin: empty set clears; privacy refuses the side channel."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from tests.ui_support import Stack


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_empty_set_clears_the_spoken_pin() -> None:
    async def go() -> None:
        async with Stack() as s:
            cookie = await s.pair("remote")
            headers = {"Cookie": cookie}
            stored = await s.http("/api/pin?set=gmail:msg/aabbcc01", headers)
            assert stored.status == 200, stored.body
            assert json.loads(stored.body)["pin"] == "gmail:msg/aabbcc01"
            cleared = await s.http("/api/pin?set=", headers)
            assert cleared.status == 200, cleared.body
            assert json.loads(cleared.body)["pin"] is None
            read = await s.http("/api/pin", headers)
            assert json.loads(read.body)["pin"] is None

    run(go())


def test_privacy_refuses_pin_and_drops_the_stored_one() -> None:
    async def go() -> None:
        async with Stack() as s:
            cookie = await s.pair("remote")
            headers = {"Cookie": cookie}
            client = await s.ws(cookie)
            stored = await s.http("/api/pin?set=gmail:msg/aabbcc01", headers)
            assert json.loads(stored.body)["pin"] == "gmail:msg/aabbcc01"
            assert (await client.request("privacy.set", {"on": True}))["ok"]
            await client.wait_for(lambda f: f["type"] == "sync.snapshot" and f["payload"]["privacy"]["on"])
            refused = await s.http("/api/pin?set=", headers)
            assert refused.status == 403
            assert s.server.hud_pin_for(client.frames[0]["payload"]["device"]["device_id"]) is None

    run(go())
