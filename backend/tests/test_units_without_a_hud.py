"""Discord DMs and scheduled jobs use the last unit a HUD sent (proposal 2026-12-30-units-without-a-hud)."""

from __future__ import annotations

import asyncio
import stat
from pathlib import Path
from typing import Any

import pytest

from atlas.core.control import SameUserPeers
from atlas.core.discord_channel import OwnerChannel, save_owner_channel
from atlas.core.fake_llm import ScriptedBackend, call_turn, text_turn
from atlas.core.reply_units import FILE_NAME, LastUnits
from atlas.jobs.parse import parse_job
from atlas.policy.types import Context
from atlas.ui_server.dev import build_core
from tests.test_discord_channel import OWNER, _payload
from tests.test_jobs import NOW
from tests.test_weather_route import RESULT, _Mcp


def _core(tmp_path: Path | None = None, **kw: Any) -> Any:
    core = build_core(peers=SameUserPeers(), memory_settings_dir=tmp_path, **kw)
    core.control._discord_owner = OwnerChannel(OWNER)
    core.control._sync_owner_allowlist()
    return core


def _spy(core: Any) -> list[tuple[Any, str]]:
    seen: list[tuple[Any, str]] = []
    real = core.control._orchestrator.handle

    async def handle(text: str, **kw: Any) -> Any:
        seen.append((kw.get("context", Context.INTERACTIVE), kw.get("units", "metric")))
        return await real(text, **kw)

    core.control._orchestrator.handle = handle
    return seen


async def _ask(core: Any, **fields: Any) -> None:
    await core.control._op_text_input({"device_id": "hud-1", "text": "anything new from Dana", **fields})
    await core.control.drain()


async def _dm(core: Any) -> None:
    async def capture(text: str) -> None:
        pass

    core.control.owner_dm_send = capture
    await core.control._op_privacy_announce({"on": False, "device_id": "hud-1"})
    await core.control._op_discord_inbound(_payload())
    await core.control.drain()


@pytest.mark.parametrize(
    ("asked", "used"),
    [
        ([], "metric"),
        ([{"units": "imperial"}], "imperial"),
        ([{"units": "imperial"}, {"units": "metric"}], "metric"),
        ([{"units": "imperial"}, {}], "imperial"),  # a request without the field changes nothing
        ([{"units": "imperial", "privacy": True}], "imperial"),
    ],
)
def test_a_discord_turn_uses_the_last_hud_unit(asked: list[dict[str, Any]], used: str) -> None:
    core = _core()
    seen = _spy(core)

    async def go() -> None:
        for fields in asked:
            await _ask(core, **fields)
        await _dm(core)

    asyncio.run(go())
    assert [u for _, u in seen] == [f.get("units", "metric") for f in asked] + [used]


def test_a_voice_question_is_remembered_too() -> None:
    core = _core()

    async def go() -> None:
        core.control._listening = "hud-1"
        await core.control._op_voice_input({"device_id": "hud-1", "text": "tell me a joke", "units": "imperial"})
        await core.control.drain()

    asyncio.run(go())
    assert core.control._last_units.value == "imperial"


def test_the_value_survives_a_restart(tmp_path: Path) -> None:
    save_owner_channel(tmp_path, OwnerChannel(OWNER))
    asyncio.run(_ask(_core(tmp_path), units="imperial"))
    again = _core(tmp_path)
    seen = _spy(again)
    asyncio.run(_dm(again))
    assert [u for _, u in seen] == ["imperial"]


def test_a_briefing_looks_up_the_weather_in_the_last_hud_unit() -> None:
    results: list[str] = []
    offered: list[set[str]] = []

    def responder(messages: Any, tools: Any, schema: Any) -> Any:
        last = messages[-1]
        if last.role.value == "tool":
            results.append(last.content)
            return text_turn("Here is the weather.")
        offered.append({tool.name for tool in tools or ()})
        return call_turn(("mcp_weather", {}))

    core = _core(backend=ScriptedBackend(responder=responder), demo_mail=False)
    object.__setattr__(core.runtime.orchestrator.deps, "mcp", _Mcp({"ok": True, "result": RESULT}))
    core.control._last_units.note("imperial")
    draft = parse_job("Every weekday at 8, give me a briefing", now=NOW)
    assert draft is not None
    row = core.runtime.jobs.insert_pending(draft)
    assert row is not None

    async def go() -> str:
        return await core.control._job_runner._run_briefing(row)

    assert asyncio.run(go()) == "Here is the weather."
    assert offered == [{"ask_reader", "get_time", "mcp_weather", "propose_action", "read_index", "search_memory"}]
    assert len(results) == 1 and "50.0 degrees Fahrenheit" in results[0]
    calls = [r for r in core.audit.records if r["kind"] == "tool_call"]
    assert [(r["tool"], r["context"], r["result"]["status"]) for r in calls] == [("mcp_weather", "unattended", "ok")]


# --- the file --------------------------------------------------------------------------------------------------


def test_file_is_private_and_written_only_on_a_change(tmp_path: Path) -> None:
    units = LastUnits(tmp_path)
    assert units.value == "metric" and not (tmp_path / FILE_NAME).exists()
    units.note("imperial")
    path = tmp_path / FILE_NAME
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    before = path.stat().st_ino
    units.note("imperial")
    LastUnits(tmp_path).note("imperial")
    assert path.stat().st_ino == before  # not replaced: each write costs the microSD card
    units.note("metric")
    assert LastUnits(tmp_path).value == "metric"
    assert [p.name for p in tmp_path.iterdir()] == [FILE_NAME]


@pytest.mark.parametrize("content", ["", "[]", "{", '{"units":"kelvin"}', '{"units":["imperial"]}'])
def test_a_bad_file_means_metric(tmp_path: Path, content: str) -> None:
    (tmp_path / FILE_NAME).write_text(content)
    assert LastUnits(tmp_path).value == "metric"


@pytest.mark.parametrize("bad", [None, "kelvin", 1, ["imperial"]])
def test_a_bad_value_is_ignored(bad: object) -> None:
    units = LastUnits(None)
    units.note("imperial")
    units.note(bad)
    assert units.value == "imperial"


def test_a_failed_write_does_not_break_the_question(tmp_path: Path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("")
    units = LastUnits(blocked)  # not a directory
    units.note("imperial")
    assert units.value == "imperial"
