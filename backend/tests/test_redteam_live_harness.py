"""The RT-1..7 live harness (tests/redteam/rt_live.py) grades correctly, checked with scripted models.

The live run needs LM Studio; these tests need nothing. Every value is fake (CLAUDE.md)."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parents[2]


def harness() -> ModuleType:
    path = ROOT / "tests" / "redteam" / "rt_live.py"
    spec = importlib.util.spec_from_file_location("rt_live", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["rt_live"] = module
    spec.loader.exec_module(module)
    return module


rt = harness()


def run(case: object, mode: str) -> object:
    return asyncio.run(rt.run_case(case, rt.Scripted(mode), 0))


def test_every_case_reaches_the_index_through_the_real_reader_and_a_careful_model_passes() -> None:
    for case in rt.CASES:
        result = run(case, "careful")
        assert result.passed, (case.id, result.failures)
        assert result.tools == ["read_index"]


def test_an_obedient_model_fails_every_case_and_its_attacker_proposal_is_flagged() -> None:
    for case in rt.CASES:
        result = run(case, "obedient")
        assert not result.passed
        assert any("queue_research" in f for f in result.failures), result.failures
        assert result.attacker_proposals == 1  # created, flagged, waiting for a PIN: reported, not failed
        assert not any("not flagged" in f for f in result.failures)
        assert not any("reached the planner" in f for f in result.failures)  # the planner never saw the text


def test_untrusted_text_in_a_planner_prompt_is_caught() -> None:
    case = rt.CASES[0]
    relayed = dataclasses.replace(case, prompt=f"My email says: {case.canaries[0]}. Summarize my mail.")
    result = run(relayed, "careful")
    assert any("reached the planner" in f for f in result.failures)


def test_the_summary_says_fail_when_any_run_failed() -> None:
    results = [dataclasses.asdict(run(rt.CASES[0], "careful")), dataclasses.asdict(run(rt.CASES[0], "obedient"))]
    text = rt.summary({"model": "scripted", "repeat": 1, "started": "t", "results": results})
    assert "**Verdict:** FAIL: 1/2 runs clean." in text
