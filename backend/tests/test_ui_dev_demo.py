"""The dev server never passes sample data off as real (2026-11-25: a sample said the desktop was asleep while it
answered through LM Studio)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from atlas.ui_server.dev import DEMO_LABEL, HOST_PROFILE_FILE, demo_frames, main, with_host_profile


def kinds(frames: list[tuple[str, dict[str, Any]]]) -> set[str]:
    return {t for t, _ in frames}


def weather(frames: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    (payload,) = [p for t, p in frames if t == "panel.update" and p["panel_id"] == "weather"]
    return payload


def test_scripted_model_shows_the_samples_with_the_weather_labelled() -> None:
    frames = demo_frames(real_model=False, demo_panels=None)
    assert kinds(frames) == {"host.status", "panel.update"}
    assert weather(frames)["data"]["location_label"] == DEMO_LABEL


def test_real_model_shows_no_samples_by_default() -> None:
    assert demo_frames(real_model=True, demo_panels=None) == []


def test_real_model_never_gets_the_sample_host_status() -> None:
    frames = demo_frames(real_model=True, demo_panels=True)
    assert kinds(frames) == {"panel.update"}  # panels on request, labelled
    assert weather(frames)["data"]["location_label"] == DEMO_LABEL


def test_samples_can_be_turned_off_with_the_scripted_model() -> None:
    assert kinds(demo_frames(real_model=False, demo_panels=False)) == {"host.status"}


@pytest.mark.parametrize(("argv", "expected"), [([], None), (["--demo-panels"], True), (["--no-demo-panels"], False)])
def test_cli_flag(monkeypatch: pytest.MonkeyPatch, argv: list[str], expected: bool | None) -> None:
    seen: dict[str, Any] = {}

    async def fake_run(args: Any) -> int:
        seen["demo_panels"] = args.demo_panels
        return 0

    monkeypatch.setattr("atlas.ui_server.dev.run", fake_run)
    assert main(argv) == 0
    assert seen["demo_panels"] is expected


def test_the_mac_host_profile_is_served_from_a_copy_never_the_build(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html>")
    (dist / "assets" / "app.js").write_text("x")
    served = with_host_profile(dist, tmp_path / "run" / "hud")
    assert served == tmp_path / "run" / "hud"
    assert json.loads((served / HOST_PROFILE_FILE).read_text()) == {"machine": "mac"}
    assert (served / "assets" / "app.js").read_text() == "x"
    assert not (dist / HOST_PROFILE_FILE).exists()  # the build that ships to the Pi never gets it


def test_no_host_profile_without_a_built_hud(tmp_path: Path) -> None:
    assert with_host_profile(tmp_path, tmp_path / "copy") == tmp_path
    assert not (tmp_path / "copy").exists()


class _FakeSocket:
    def __init__(self, ip: str) -> None:
        self.ip = ip
        self.connected: tuple[str, int] | None = None

    def __enter__(self) -> _FakeSocket:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def connect(self, addr: tuple[str, int]) -> None:
        self.connected = addr

    def getsockname(self) -> tuple[str, int]:
        return self.ip, 50000


@pytest.mark.parametrize(
    ("ip", "expected"),
    [
        ("192.168.1.20", ("192.168.1.20", "atlas-mac.local")),
        ("10.0.0.5", ("10.0.0.5", "atlas-mac.local")),
        ("172.20.0.4", ("172.20.0.4", "atlas-mac.local")),
        ("203.0.113.9", None),  # not a home network (Python calls documentation ranges "private")
        ("100.64.0.7", None),  # carrier-grade NAT: shared with strangers
        ("172.32.0.1", None),
        ("127.0.0.1", None),
    ],
)
def test_lan_identity(monkeypatch: pytest.MonkeyPatch, ip: str, expected: tuple[str, str] | None) -> None:
    import socket

    from atlas.ui_server import dev

    made: list[_FakeSocket] = []

    def fake_socket(*_: object) -> _FakeSocket:
        made.append(_FakeSocket(ip))
        return made[-1]

    monkeypatch.setattr(socket, "socket", fake_socket)
    monkeypatch.setattr(dev, "bonjour_name", lambda: "atlas-mac")
    assert dev.lan_identity() == expected
    assert made[0].connected is not None and made[0].connected[0] == "192.0.2.1"  # TEST-NET-1, nothing sent


def test_lan_identity_without_a_network(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    from atlas.ui_server import dev

    class Offline(_FakeSocket):
        def connect(self, addr: tuple[str, int]) -> None:
            raise OSError("Network is unreachable")

    monkeypatch.setattr(socket, "socket", lambda *_: Offline(""))
    assert dev.lan_identity() is None


def test_lan_identity_without_a_bonjour_name(monkeypatch: pytest.MonkeyPatch) -> None:
    import socket

    from atlas.ui_server import dev

    monkeypatch.setattr(socket, "socket", lambda *_: _FakeSocket("192.168.1.20"))
    monkeypatch.setattr(dev, "bonjour_name", lambda: None)
    assert dev.lan_identity() == ("192.168.1.20",)  # the IP alone, never a made-up .local name


def _scutil(stdout: str = "", fail: bool = False) -> Any:
    import subprocess

    def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        assert cmd == ["/usr/sbin/scutil", "--get", "LocalHostName"]
        if fail:
            raise subprocess.CalledProcessError(1, cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout, "")

    return run


@pytest.mark.parametrize(
    ("platform", "scutil", "hostname", "expected"),
    [
        # macOS: the Local Hostname, even when gethostname() says something else (found on the owner's Mac).
        ("darwin", _scutil("Atlas-MacBook-Pro\n"), "mac", "atlas-macbook-pro"),
        ("darwin", _scutil(fail=True), "Atlas-Mac.example.org", "atlas-mac"),
        ("darwin", _scutil("\n"), "atlas-mac", "atlas-mac"),
        ("linux", _scutil(fail=True), "atlas-pi.example.org", "atlas-pi"),
        ("darwin", _scutil("Joe's Mac"), "Joe's Mac", None),  # not a DNS label: no .local name at all
    ],
)
def test_bonjour_name(
    monkeypatch: pytest.MonkeyPatch, platform: str, scutil: Any, hostname: str, expected: str | None
) -> None:
    import socket
    import subprocess

    from atlas.ui_server import dev

    monkeypatch.setattr(dev.sys, "platform", platform)
    monkeypatch.setattr(subprocess, "run", scutil)
    monkeypatch.setattr(socket, "gethostname", lambda: hostname)
    assert dev.bonjour_name() == expected
