#!/usr/bin/env bash
# Regenerate backend/requirements-voice.lock: the `voice` extra (atlas-voice) for THIS Mac, Python 3.13, with
# SHA-256 hashes (PLAN.md §6, T6). Dev only, never shipped: the Pi's atlas-voice lock is resolved for Linux aarch64
# in the ARM64 VM when atlas-voice is deployed.
# atlas-voice runs from its own venv (backend/.venv-voice) because onnxruntime has no wheels for the dev venv's
# Python yet; the dev server starts it as a separate process on a private voice.sock.
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${ATLAS_VOICE_PYTHON:-python3.13}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
"$PY" -m venv "$tmp/venv"
"$tmp/venv/bin/pip" install --quiet "pip-tools==7.7.*"
"$tmp/venv/bin/pip-compile" \
  --quiet \
  --generate-hashes \
  --strip-extras \
  --extra voice \
  --output-file requirements-voice.lock \
  pyproject.toml
echo "Wrote requirements-voice.lock. Review the diff before committing."
