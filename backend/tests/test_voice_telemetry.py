"""onnxruntime telemetry is off wherever atlas-voice runs (measured in the ARM64 VM, 2026-12-07).

Without ORT_DISABLE_TELEMETRY, onnxruntime 1.32 on Linux writes a device id and queues ProcessInfo events (OS, process
path) under ~/.cache/Microsoft for upload. ``disable_telemetry_events()`` does not prevent that first event.
"""

from __future__ import annotations

import os
import subprocess
import sys

from tests.test_review_deploy import REPO


def test_importing_the_voice_package_turns_onnxruntime_telemetry_off() -> None:
    env = {k: v for k, v in os.environ.items() if k != "ORT_DISABLE_TELEMETRY"}
    out = subprocess.run(
        [sys.executable, "-c", "import os, atlas.voice; print(os.environ.get('ORT_DISABLE_TELEMETRY'))"],
        cwd=REPO / "backend",
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert out.stdout.strip() == "1"


def test_the_voice_unit_turns_onnxruntime_telemetry_off() -> None:
    unit = (REPO / "deploy" / "systemd" / "atlas-voice.service").read_text().splitlines()
    assert "Environment=ORT_DISABLE_TELEMETRY=1" in unit
