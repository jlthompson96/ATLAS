"""atlas-voice: tap-to-talk speech-to-text and text-to-speech (ADR 0003).

onnxruntime on Linux queues telemetry (a device id, the OS and the process path) under ~/.cache/Microsoft for upload
unless ORT_DISABLE_TELEMETRY is set; ``onnxruntime.disable_telemetry_events()`` comes too late, after the first event
(measured in the ARM64 VM, 2026-12-07). Every atlas.voice module imports this package before onnxruntime, and the
Kokoro and Piper workers inherit the environment, so this covers the Mac dev server as well as the Pi unit.
"""

from __future__ import annotations

import os

os.environ["ORT_DISABLE_TELEMETRY"] = "1"
