# Proposal: export memories as markdown

- **Date:** 2026-12-10
- **Author:** Cursor cloud agent, at the owner's request.
- **Amends:** the export row of [2026-12-10-memory.md](2026-12-10-memory.md). That design's export was a JSON array of trusted rows, bundled with the Memory tab. This change is only the export, and the file is markdown.
- **Contracts:** events.v1 MINOR **1.14.0** (from 1.13.0), services.md MINOR **1.14.0** (from 1.13.1).
- **Bumps:** events.v1 MINOR (one client message, one server message, no new code). services.md MINOR (one `core.sock` operation for `atlas-ui`). No new service, user, socket, port, credential, or egress host.
- **Status:** Applied in this change. The owner asked for the export, the PIN, and the privacy and kiosk refusals, and for the contracts to be bumped with it.

## Why

He wants a copy of what ATLAS has stored, as a file he can read, without the Memory tab (that tab is still later). The copy has to show pinned facts, facts learned from his own words (with the day they expire), and any tainted row, labelled so the tainted text cannot be read as instructions. Export is the operation the memory design already gated: PIN, not in privacy mode, not on the kiosk.

The renderer does not open a path. It formats rows from the store it is given, whether that store is a file or RAM. A separate change may put the Mac dev server and the CLI back on a RAM store; this export does not depend on which one it is.

## What

**events.v1 1.14.0.** Additive.

| Direction | Type | Payload |
|---|---|---|
| Client → server | `memory.export` | `{ "format": "markdown", "step_up_token" }` |
| Server → client | `memory.exported` | `{ "format": "markdown", "markdown", "filename": "atlas-memories.md", "count", "truncated" }` |

`memory.export` is answered by `request.result`, then `memory.exported` to the asking device only. Not in `sync.snapshot`. Withheld in privacy mode. `markdown` and `step_up_token` are `x-atlas-sensitive`.

Who may ask:

- A remote device. The kiosk is `FORBIDDEN_DEVICE`.
- Not while that device is in privacy mode (`PRIVACY_MODE`).
- A step-up token, spent once (`STEP_UP_REQUIRED`). Same PIN path as pairing a device.

No new `request.result` code. The frame stays under atlas-ui's 256 KiB WebSocket limit: `markdown` is at most 200 000 characters, and the renderer cuts earlier (180 000 bytes) and sets `truncated`.

**services.md 1.14.0.** On `core.sock`, `atlas-ui` may call `memory.export` with `format: "markdown"`. No other peer. atlas-core returns the markdown in the reply. It does not publish an event, log the text, or write a new file. atlas-ui checks the device, privacy mode, and the token before it forwards.

**The file.** Three sections, always, in this order: Pinned, Learned, Untrusted. Inside each, oldest `created_at` first, then row id. Expired rows (`expires_at` in the past) are omitted, not deleted. Each row has its created time and its source (`kind` and resource id). Learned rows, and any other row with an expiry, also show that time. Pinned trusted rows are the explicit section. Unpinned trusted rows are the learned section. A tainted row is Untrusted even if it is pinned. Untrusted text is passed through a control-character escape and wrapped in a code fence longer than any backtick line inside it, so a row that says "ignore previous instructions" stays inside the fence. Trusted text is a blockquote, so a row that starts with `#` does not become a heading of the file.

**CLI.** `python -m atlas.core.cli --export-memory PATH` writes that file and exits. `PATH` of `-` writes the markdown to stdout and nothing else. It opens `--memory` and does not start the model. The Mac CLI default is `:memory:` for this process (decision 8), so a default export is that RAM store; pass `--memory <path>` to export a file. The PIN gate is the HUD path. The CLI is the local process.

**HUD.** Settings → Export memories (.md), on a device that can approve. It asks for the PIN, then downloads `atlas-memories.md`. The Memory tab is not part of this change.

## Who is affected

- atlas-ui and the HUD learn one client message and one server message. Old clients ignore the server message (MINOR).
- atlas-core answers `memory.export` for atlas-ui only.
- No other service's socket, allowlist, or credential changes.
