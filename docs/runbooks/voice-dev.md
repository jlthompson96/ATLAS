# Runbook: talk to ATLAS on your Mac (tap-to-talk)

Source: [ADR 0003](../adr/0003-voice-from-client-device.md) (voice through the browser's microphone), proposal [2026-11-29-voice-tap-to-talk](../../contracts/proposals/2026-11-29-voice-tap-to-talk.md) (events.v1 1.3.0, services.md 1.6.0), PLAN §2.6 (Moonshine STT, Piper TTS). Code: `backend/atlas/voice/`, `backend/atlas/ui_server/voice.py`, `frontend/hud/src/lib/voice/`.

This is the Phase 3 proof of concept on the Mac: you hold a key or press the Talk button in the HUD and speak, ATLAS transcribes, answers with the model, and speaks the answer back in the same browser tab. Nothing leaves the machine: the microphone audio goes to `atlas-ui` over the HUD's WSS connection, then to `atlas-voice` over a Unix socket, and is never written to disk or logged.

## One-time setup

atlas-voice runs from its own Python 3.13 venv, because onnxruntime has no wheels yet for the dev venv's Python (3.15). 3.13 also matches the Pi.

```sh
brew install python@3.13                                              # once
cd backend
python3.13 -m venv .venv-voice
.venv-voice/bin/pip install --require-hashes -r requirements-voice-mac.lock
.venv-voice/bin/python -m atlas.voice fetch --models .atlas-dev/models   # ~500 MB (every pinned voice), SHA-256 checked
.venv-voice/bin/python -m atlas.voice selftest --models .atlas-dev/models
```

The self-test has the default voice (`jarvis-deep`, Kokoro; `--tts-voice lessac` for Piper) say a sentence and Moonshine transcribe it. Expect something like `stt: 'The weather in Boston is sunny and 72 degrees.'` and `word overlap 80%` (Moonshine writes numbers as digits).

What gets installed (`requirements-voice-mac.lock`, hash-pinned, Mac only, never shipped; the Pi's `requirements-voice.lock` pins the same versions as Linux aarch64 wheels):

| Package | Why | Licence |
|---|---|---|
| `onnxruntime` (Microsoft) | Runs Moonshine, Piper, and Kokoro. Pulls `numpy`, `protobuf`, `flatbuffers`, `packaging`. | MIT |
| `piper-tts` 1.8 (Open Home Foundation) | Text to speech, run in its own process (`atlas.voice.piper_worker`). Pulls `pathvalidate`. | GPL-3.0 |
| `kokoro-onnx` 0.6 (and phonemizer / espeakng-loader) | Kokoro TTS for the **jarvis-*** blends and the stock **bm_*** voices (`atlas.voice.kokoro_worker`). | Apache-2.0 |

Telemetry: onnxruntime on Linux writes a device id and queues telemetry events (OS, process path) under `~/.cache/Microsoft/DeveloperTools/.onnxruntime/` unless `ORT_DISABLE_TELEMETRY=1`. `atlas/voice/__init__.py` sets it for every voice process, workers included, and the Pi unit sets it as well.

Moonshine runs on our own ~80-line ONNX runner (`atlas/voice/moonshine.py`) instead of `useful-moonshine-onnx`, which would pull numba, librosa, tokenizers and huggingface-hub.

Models (`atlas/voice/models.py`: fixed Hugging Face commits plus SHA-256; `fetch` refuses a mismatch and the service re-checks at every start):

| File | Model | Licence |
|---|---|---|
| `moonshine-base-encoder.onnx`, `moonshine-base-decoder.onnx`, `moonshine-tokenizer.json` | Moonshine base, English, float | MIT |
| `en_US-lessac-medium.onnx` (+ `.json`) | Piper voice **lessac**, 22.05 kHz | Model MIT; training data Blizzard 2013, non-commercial (fine under PLAN A10: personal use only) |
| `en_GB-alan-medium.onnx` (+ `.json`) | Piper voice **alan** (British male), 22.05 kHz | Model MIT; personal use under PLAN A10 |
| `kokoro-v1.0.int8.onnx`, `voices-v1.0.bin` | Kokoro v1.0, 24 kHz; `voices-v1.0.bin` holds the stock voices **bm_lewis**, **bm_george**, **bm_fable** | Apache-2.0 |
| `jarvis-deep.npy`, `jarvis-prime.npy`, `jarvis-classic.npy` | Kokoro style vectors **jarvis-deep** (the default), **jarvis-prime**, **jarvis-classic** (broduer/Jarvis) | Apache-2.0; British-butler style blends, **not** a Paul Bettany / Marvel clone |

Switch voices at runtime in **Settings → Spoken voice (TTS)**, or with `--tts-voice`. The default is `jarvis-deep` (owner, 2026-12-02). The ids are `TTS_VOICES` in `backend/atlas/voice/models.py`. Celebrity / film voice clones are not supported: ATLAS only loads the pinned voices above.

## Run it

With the model on this Mac (LM Studio, Gemma 4 E4B loaded, server on `127.0.0.1:1234`):

```sh
~/.lmstudio/bin/lms server start
~/.lmstudio/bin/lms load google/gemma-4-e4b --context-length 16384 -y
cd backend
# Default voice is jarvis-deep. Piper GB: --tts-voice alan. US Piper: --tts-voice lessac.
.venv/bin/python -m atlas.ui_server.dev --voice --tts-voice jarvis-deep \
  --backend lmstudio --base-url http://127.0.0.1:1234 \
  --model google/gemma-4-e4b --reasoning-effort none --no-hostd
```

`--voice` works with the scripted model too (`python -m atlas.ui_server.dev --voice`). The startup lines end with `Voice: on (TTS …).` If you see `Voice: off (...)`, the line says what is missing.

Open https://localhost:8443 and pair as in [ui-dev.md](ui-dev.md). Then:

- **Press Talk** and speak. ATLAS notices when you stop (about 0.7 s of quiet) and answers; you can also press **Stop** yourself. If it hears nothing that sounds like speech within 6 s, it gives up quietly.
- **Or hold Space** (anywhere except a text box or a button), speak, let go. Holding never ends on silence, so a long pause mid-sentence is fine. **Esc** throws the recording away.
- The first time, the browser asks for the microphone. Allow it. The page sends `Permissions-Policy: microphone=(self)`, so only the HUD itself can ask.
- The orb goes listening → thinking → speaking → idle. The reply plays in the same tab, and the orb's speaking animation follows the audio's own loudness envelope.
- Speaking interrupts ATLAS while it talks (barge-in). Typing does too.
- Recordings stop on their own at 29 s.

How Talk decides you've finished (`frontend/hud/src/lib/voice/endpoint.ts`): the first 160 ms learn the room's noise, a frame counts as speech when it is clearly louder than that, and after at least 250 ms of speech, 700 ms of quiet ends the turn (PLAN §3.3 allows 700 ms at most). It uses the loudness the microphone code already measures: no model, no new dependency. In a loud room (TV, fan right next to the mic) hold Space instead.

## From your phone (same Wi-Fi)

The microphone only works on an HTTPS page the phone trusts, so the phone needs the dev CA once.

```sh
cd backend
.venv/bin/python -m atlas.ui_server.dev --voice --lan \
  --backend lmstudio --base-url http://127.0.0.1:1234 --model google/gemma-4-e4b --reasoning-effort none --no-hostd
```

The startup lines add `On your home network (phone): https://<your-mac>.local:8443 or https://192.168.x.y:8443`.

What `--lan` changes:

- atlas-ui also listens on the Mac's home-network address (10.x, 172.16–31.x or 192.168.x only; never on every address, and not at all if the Mac has no such address, in which case it says so and stays on localhost).
- It allows those two origins as well as localhost.
- `<your-mac>.local` is the Mac's **Local Hostname** (System Settings → General → Sharing; `scutil --get LocalHostName`), which is what the phone resolves. It is often not the same as `hostname`. If the Mac has no usable one, only the IP address is printed.
- It uses its own certificate in `backend/.atlas-dev/tls-lan/`, naming `<your-mac>.local`, the IP address, and localhost. When the Mac's IP address changes (a new DHCP lease, another network), the next start makes a **new** CA and certificate, and the phone has to trust the new `ca.pem` again. The CA's private key is never saved: it signs that one certificate and is thrown away, so a phone that trusts it can't be fooled about any other site.
- `--lan` needs a fixed `--port` (the default 8443 is fine).
- **https://localhost:8443 on the Mac uses that certificate too**, so a Mac that trusts `tls/ca.pem` still warns. Trust the new one (the startup lines print this command with the path filled in), then restart the browser:

  ```sh
  security add-trusted-cert -r trustRoot -k ~/Library/Keychains/login.keychain-db backend/.atlas-dev/tls-lan/ca.pem
  ```

  Or click **Advanced → Proceed to localhost**: the microphone and the WebSocket still work after that.

Once per certificate, on an iPhone:

1. Send `backend/.atlas-dev/tls-lan/ca.pem` to the phone with AirDrop (or open it from Files). iOS says "Profile Downloaded".
2. **Settings → General → VPN & Device Management**: tap the "ATLAS dev" profile, **Install**.
3. **Settings → General → About → Certificate Trust Settings**: turn on full trust for it. Without this step Safari still refuses the page.
4. When the Mac's IP changes and a new CA is made, delete the old profile in the same place and install the new one.

On Android: **Settings → Security → Encryption & credentials → Install a certificate → CA certificate**, pick `ca.pem`.

Then:

- The first `--lan` start, macOS may ask whether Python may accept incoming network connections. Allow it, or the phone can't connect (System Settings → Network → Firewall, if you said no).
- On the phone, open the printed `https://<your-mac>.local:8443` (or the IP address if `.local` doesn't resolve on your network) and pair with the printed code. Pairing is per browser, so the phone is its own device; revoke it with `python -m atlas.ui_server devices` / `revoke` like any other ([ui-dev.md](ui-dev.md)).
- Press **Talk**. Allow the microphone. Speak, stop, and the answer plays on the phone. Keep the screen on and Safari in front: iOS stops the microphone when the page goes to the background or the screen locks.
- When you're done, stop the dev server (Ctrl-C). Nothing keeps listening on the LAN afterwards.

Anyone on your Wi-Fi can reach the pairing page while `--lan` is running, but without a pairing code (10 minutes, single use) they get nothing: every request and the WebSocket need a paired device's cookie, and the server checks the `Origin`. Don't use `--lan` on a network you don't trust (café, hotel).

Turn voice off for one device (it takes effect at the next press, no reconnect needed):

```sh
.venv/bin/python -m atlas.ui_server voice dev-1a2b3c4d5e6f off --state-dir .atlas-dev/state
.venv/bin/python -m atlas.ui_server devices --state-dir .atlas-dev/state     # shows "voice on/off"
```

## Measured on this Mac (2026-11-29, M4 Pro, local Gemma)

The question was "What is the capital of Australia?", held for 4 s, in headless Chrome with a fake microphone:

| Stage | Time |
|---|---|
| Release → transcript (Moonshine base, 3.9 s of audio) | 37 ms |
| Transcript → reply (Gemma 4 E4B, local) | ~1.1 s |
| Reply → first Piper audio | 73 ms |
| Playback lead (`t_play`) | 200 ms |
| **Release → first audio** | **≈ 1.3 s** (Phase 3 target: p50 ≤ 3.0 s) |

These are Mac numbers: they don't count for B1/B3 or the Phase 3 exit, which are measured on the Pi.

## Check it in a real browser without talking

Chrome can play a WAV file as its microphone. On macOS headless Chrome its audio service sandbox has to be off for that (otherwise the fake microphone records silence):

```sh
cd frontend/hud
CHROME_EXTRA_ARGS="--use-fake-ui-for-media-stream --use-fake-device-for-media-stream \
  --use-file-for-fake-audio-capture=/path/to/question-48k.wav --disable-features=AudioServiceSandbox \
  --autoplay-policy=no-user-gesture-required" \
node scripts/browser-check.mjs https://localhost:8443/ --insecure --cookie '__Host-atlas-device=<token>' --wait 2500 \
  --eval "(async () => { const s = (ms) => new Promise((r) => setTimeout(r, ms));
    window.dispatchEvent(new KeyboardEvent('keydown', { code: 'Space', key: ' ' })); await s(4000);
    window.dispatchEvent(new KeyboardEvent('keyup', { code: 'Space', key: ' ' })); await s(9000);
    return JSON.stringify([...document.querySelectorAll('.log .line')].map((l) => l.textContent.trim())); })()"
```

Make the WAV with Piper (16-bit mono; 48 kHz worked, 16 kHz recorded silence in one run) and put a second of silence before the speech. The run of 2026-11-29 printed both transcript lines, with no CSP violations, off-origin requests or console errors.

## How it fits together

```text
browser (AudioWorklet → 16 kHz s16le, 100 ms ptt.audio frames)
  └─WSS─▶ atlas-ui  VoiceDesk: one recording at a time, ≤ 30 s, ≤ 1.5× real time, chunks in order
              ├─ voice.sock ─▶ atlas-voice: Moonshine STT → text
              ├─ core.sock: voice.start / voice.input / voice.cancel / voice.spoken ─▶ atlas-core (runs the turn, owns the orb)
              └─ assistant transcript.final (source "voice") → voice.sock tts → Piper/Kokoro → tts.audio to that device only
                                                                                         + audio.level (tts) to every device
```

On the Mac, the dev runner starts atlas-voice itself (`.venv-voice/bin/python -m atlas.voice serve --dev-peers`) on a private `voice.sock` next to `core.sock`. `--dev-peers` accepts any process of your own user, because a Mac has no `atlas-ui` Unix user; the socket's directory is 0700.

## Not done yet (Phase 3 on the Pi)

- **atlas-voice on the Pi:** the Linux aarch64 lock is `requirements-voice.lock` (same pins as the Mac lock, from `scripts/relock-pi.sh voice`; cross-check in the VM as in [vm.md](vm.md)). `MemoryDenyWriteExecute=yes` works under the unit's sandbox (VM, 2026-12-07; peak 620 MB). Still to do: models placed at deploy with their SHA-256, `MemoryMax=` re-measured on the Pi, and `atlas-voice yes` in `services.conf`. Only then does `provision-pi.sh` write `atlas-ui.service.d/voice.conf`, which pulls in `atlas-voice.socket` and sets `ATLAS_UI_VOICE_SOCKET`. While it is `no`, provisioning removes that drop-in and stops the socket, so a Pi without models never starts the service (on 2026-12-04 it looped every 2 s; with the start limit it ended as a failed unit).
- **Voice health on the Pi:** atlas-core still can't open `voice.sock` (atlas-ui only), so its own `host.status.voice` stays `unavailable`. atlas-ui pings the socket every few seconds and overwrites `voice.status` on the frames it sends to the HUD (so the badge shows TAP TO TALK when the service is up).
- **Benchmarks:** B1 (STT on the Pi, utterances recorded through the browser), B3 (Piper vs Kokoro on the Pi), B9 (A/V sync on the client device), LT-1..4 over 100 utterances.
- **Streaming STT** (Moonshine streaming, `transcript.partial`). End of turn on silence is energy-based in the HUD (above); a model VAD (Silero) on atlas-voice could come later if it cuts people off.
- **iOS Safari:** worked end to end on the owner's iPhone over `--lan` on 2026-11-30 (Talk, speak, answer played on the phone). Not measured yet: latency from the phone, how often Talk ends too early or too late, and what happens when the screen locks mid-turn.
- **Review:** the new atlas-ui and atlas-voice surface (audio limits, the socket, `can_talk`) hasn't had the reviewer pass yet.
