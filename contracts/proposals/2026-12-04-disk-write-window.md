# Proposal: say which window `host.status.pi.disk_write_mb_24h` covers (`disk_write_window`)

- **Date:** 2026-12-04
- **Author:** Claude (Opus 5.5), at the owner's request ("fix the label to say since boot").
- **Contract:** `contracts/events.v1.schema.json`, `$defs.HostStatus.properties.pi`.
- **Bump:** events.v1 MINOR to **1.11.0**: one new optional field. Nothing is renamed or removed.
- **Status:** Approved by the owner 2026-12-04. Applied as events.v1 1.11.0.

## What

Add an optional enum to `HostStatus.pi`:

```json
"disk_write_window": {
  "enum": ["since_boot", "last_24h", "daily_average"],
  "description": "Since 1.11.0. What disk_write_mb_24h covers. since_boot: the machine has been up under a day, so the figure is every write since boot. last_24h: the change over the last 24 h. daily_average: atlas-core restarted within the last day on a machine up longer, so the figure is the average daily rate since boot. Absent: treat as last_24h."
}
```

`disk_write_mb_24h` keeps its name and meaning. It is still the number to compare with the 100 MB/day microSD budget (PLAN §3.5).

## Why

`_WriteWindow.observe` (`backend/atlas/core/hoststatus.py`) already picks one of these three windows:

1. Up less than a day: the whole since-boot total.
2. A sample about 24 h old exists: the delta to it.
3. Otherwise (atlas-core restarted within the day): the since-boot total scaled to a day.

The HUD can't tell which one it got, so it always labels the figure "Writes 24 h". On 2026-12-04 the Pi had been up an hour, with three releases deployed after the boot, and the System panel showed "Writes 24 h: 297 / 100 MB". That was one hour's writes, not a day's. The owner asked for the label to say "since boot" in that case.

## HUD

| `disk_write_window` | Label |
|---|---|
| `since_boot` | Writes since boot |
| `last_24h`, or absent | Writes 24 h |
| `daily_average` | Writes / day (avg) |

The budget bar stays in all three cases. A since-boot figure over 100 MB still means the day is over budget.

## Who is affected

| Component | Change |
|---|---|
| atlas-core (`hoststatus.py`, `macmetrics.py`) | `_WriteWindow.observe` returns the window with the figure, and both readers send it. |
| atlas-ui (`model.py`) | None needed. The field is optional, so the default `host.status` stays valid. |
| HUD | Regenerated types; System panel label from the table above. |
| Mock scenarios | Optional. Existing ones stay valid. |
| Older HUD | Ignores the field and keeps showing "Writes 24 h". |
| Older atlas-core | Doesn't send the field; the new HUD shows "Writes 24 h". |
