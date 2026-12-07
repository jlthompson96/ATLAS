"""The core and executor Pi locks: strict-validator clean, and the same reviewed pins as the audit lock."""

from __future__ import annotations

import re
import tomllib

import pytest

from tests.test_review_deploy import REPO, bash

BACKEND = REPO / "backend"


def _pins(name: str) -> list[str]:
    return [
        line for line in (BACKEND / f"requirements-{name}.lock").read_text().splitlines() if not line.startswith("#")
    ]


@pytest.mark.parametrize("name", ["core", "executor"])
def test_lock_passes_the_release_validator_and_matches_the_audit_lock(name: str) -> None:
    result = bash(f'validate_lock "{BACKEND / f"requirements-{name}.lock"}"')
    assert result.returncode == 0, result.stderr
    assert _pins(name) == _pins("audit")


def test_extras_pin_the_same_cryptography_range() -> None:
    extras = tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]["optional-dependencies"]
    assert extras["core"] == extras["executor"] == extras["audit"] == ["cryptography>=46,<48"]
    assert tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]["dependencies"] == []


DEPLOY = REPO / "deploy" / "provisioning" / "deploy.sh"


def _mac_only_locks() -> set[str]:
    match = re.search(r'^mac_only_locks="([^"]*)"$', DEPLOY.read_text(), re.MULTILINE)
    assert match, "deploy.sh no longer names its Mac-only locks"
    return set(match.group(1).split())


def test_every_shipped_lock_passes_the_release_validator() -> None:
    """atlas-release validates the lock of every service in services.conf, enabled or not: one bad lock aborts a deploy."""
    tracked = {f"backend/{p.name}" for p in BACKEND.glob("requirements-*.lock")}
    shipped = tracked - _mac_only_locks()
    assert shipped, "no lock would ship"
    for lock in sorted(shipped):
        result = bash(f'validate_lock "{REPO / lock}"')
        assert result.returncode == 0, f"{lock}: {result.stderr}"


def test_the_mac_voice_lock_never_ships() -> None:
    assert _mac_only_locks() == {"backend/requirements-dev.lock", "backend/requirements-voice-mac.lock"}
    # Why: its pip-compile "# via" lines are refused by atlas-release.
    assert bash(f'validate_lock "{BACKEND / "requirements-voice-mac.lock"}"').returncode != 0


_PIN = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)")


def _versions(lock: str) -> dict[str, str]:
    found = (_PIN.match(line) for line in (BACKEND / lock).read_text().splitlines())
    return {m.group(1).lower().replace("_", "-"): m.group(2) for m in found if m}


def test_the_pi_voice_lock_pins_the_reviewed_mac_versions() -> None:
    """atlas-release builds venv/atlas-voice from requirements-voice.lock. It is relock-pi.sh over the Mac lock's pins
    (one aarch64 wheel hash each), so the two never drift: re-run relock-pi.sh after relock-voice.sh."""
    pi = _versions("requirements-voice.lock")
    assert pi, "no pins in the Pi voice lock"
    assert pi == _versions("requirements-voice-mac.lock")
    assert sum(
        "--hash=sha256:" in line for line in (BACKEND / "requirements-voice.lock").read_text().splitlines()
    ) == len(pi)
