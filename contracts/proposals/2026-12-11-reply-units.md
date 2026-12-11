# Proposal: replies use the HUD's temperature unit

- **Date:** 2026-12-11
- **Author:** Claude Code (local session), at the owner's request ("option A").
- **Contracts:** events.v1 MINOR **1.17.0** (from 1.16.0). services.md: no change (the `core.sock` `text.input` / `voice.input` bodies aren't listed there; they are documented in `backend/atlas/core/control.py`).
- **Bumps:** events.v1 MINOR: one optional field on an existing client payload, and one new payload definition for `ptt.start`, which today takes `Empty`. All additive: a HUD that doesn't send the field gets today's behaviour. No new message, code, service, socket, credential or egress host.
- **Status:** Approved by Joey on 2026-12-11 as proposed (field name `units`; Withings weight in pounds left for a later change). Applied in this change.

## Why

On 2026-12-11 the owner asked "How's the weather at home?" with **Settings → Temperature** set to Fahrenheit and got the answer in Celsius and km/h.

The setting is a per-browser display preference (`frontend/hud/src/lib/state/settings.svelte.ts`). The Weather panel converts at display time, because the contract's data is always Celsius and km/h (`WeatherPanel`, events.v1). Nothing tells `atlas-core` which unit the person asking is reading, so `mcp_weather` (`backend/atlas/core/tools.py`, `McpWeather`) always hands the planner `… 5.1 C (feels 1.4) … wind 12.4 kph`, and the model repeats it.

Letting the model convert isn't the fix. Gemma 4 E4B (ADR 0004) is unreliable at arithmetic, and a reply that says 41 °F where the tool said 5.1 °C is a number nobody checked. The tool should give the model the figures already in the unit the reply needs.

## What

### events.v1 1.17.0

A new definition, and an optional field on two client payloads:

```json
"ReplyUnits": {
  "enum": ["metric", "imperial"],
  "description": "Units the asking device reads: metric = °C and km/h, imperial = °F and mph. Absent means metric. A display preference only; never logged as content, never stored."
},
"TextInput": { "type": "object", "additionalProperties": false, "required": ["text"],
  "properties": {
    "text": { "...": "unchanged" },
    "units": { "$ref": "#/$defs/ReplyUnits" } } },
"PttStart": { "type": "object", "additionalProperties": false,
  "properties": { "units": { "$ref": "#/$defs/ReplyUnits" } } }
```

`ptt.start` maps to `PttStart` instead of `Empty`. An empty `ptt.start` payload stays valid.

The value is an enum, not free text, so it isn't sensitive under the "every free-text client string is sensitive" rule and can be logged.

**`contracts/README.md`**, a new rule under the event stream:

> **Reply units (since events.v1 1.17.0).** `text.input` and `ptt.start` may carry `units` (`metric` or `imperial`) from the HUD's temperature setting: Fahrenheit sends `imperial`, Celsius sends `metric`, and `auto` sends whichever the browser's region implies. atlas-ui passes it to atlas-core with that request only. Tools that return measurements give them in that unit, so the model never converts. Absent means metric. Panel data stays Celsius and km/h; the HUD still converts panels itself. Allowed on every device, the kiosk included, and in privacy mode.

### Who does what (no contract text, for review)

- **HUD.** Sends `units` on every `text.input` and `ptt.start`, from `settings.temperatureUnit` (`f` → `imperial`, `c` → `metric`). It's the same unit the Weather panel already shows on that device, mph included.
- **atlas-ui.** Copies `units` onto the `core.sock` `text.input` body. For voice, it remembers the value from that device's `ptt.start` and adds it to the `voice.input` it sends after transcription. An absent or unknown value is left out, which means metric.
- **atlas-core.** `ControlServer` reads `units` from `text.input` / `voice.input` and puts it on the request (`RequestCtx.units`, default `metric`). `McpWeather` formats from the same Celsius and km/h data, converted in code: `weather at home: 41.2 F (feels 34.5), Clear, high 52.3 / low 35.4, wind 7.7 mph`. The conversion is in the tool and tested, with one decimal place as the Celsius output has today (the panel shows whole degrees; the model may round further). Other tools that return measurements can use the same field later. For example, `get_withings` could give weight in pounds; that's a separate change, not part of this one.
- **Requests saved while the desktop was down** are answered with the unit of the turn that delivers them. The queue keeps text only, as now.
- **Mock server and scenarios** accept the field. The interactive mock echoes the unit in its canned weather reply, so the HUD can be tested without the real core.

## Who is affected

| Component | Change |
|---|---|
| `frontend/hud` | Send `units`; regenerate `src/lib/generated/events.ts` (`npm run gen:types`) |
| `backend/atlas/ui_server` | Forward `units` (text now, voice from `ptt.start`); mock accepts it |
| `backend/atlas/core` | `RequestCtx.units`; `McpWeather` formats °F and mph when imperial |
| Tests | Contract examples for both payloads with and without `units`; atlas-ui forwarding; `McpWeather` in both units; HUD sends the field |
| Other services | None |

## Alternatives considered

- **A units setting on the Pi** (`weather.json` or `memory-settings.json`). No contract change, but it's a second setting that can disagree with the HUD the owner is looking at, and it can't differ per device (a phone in Celsius, the desktop browser in Fahrenheit).
- **Tell the model the preference and let it convert.** Unreliable on this model, and the converted numbers aren't checked by anything.
- **`temperature_unit: "c" | "f"`** instead of `units`. Matches the HUD setting's name, but wind (and later weight or distance) follows the same choice, so one `units` value names what it actually controls.
