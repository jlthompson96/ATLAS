# Runbook: R3 Phase 5/6 closeout

From [ROADMAP.md](../ROADMAP.md) R3. **Full walkthrough:** [forward-ops-guide.md](forward-ops-guide.md) Part D. Code already includes overnight workers, executor, and digest in default layouts. This runbook is the Pi proof.

## Overnight research (7 nights)

1. Confirm `atlas-research` and `atlas-search` are active; hostd + WoL work (R1).
2. Approve one `research.schedule` from the HUD (question + interval ≥ 60 min) with PIN.
3. Leave the desktop able to wake (Fast Startup off, NIC wake, LM Studio / hostd per [research-dev.md](research-dev.md)).
4. For seven consecutive nights, confirm:
   - schedule runs inside 01:00–06:00 local
   - wake retries / `WAKE_FAILED` behave as coded if WoL fails
   - morning digest panel shows notes (layouts now include `digest` by default)
5. Record the trial in HANDOFF when done.

Mac rehearsal: `--research --research-overnight` in [research-dev.md](research-dev.md).

## Write path on Pi

Maintenance window (overlay off):

1. Install send/poster credentials via `store-credential.sh` (never paste into chat).
2. Write `/etc/atlas/allowlists.json` (recipients / Discord channels) per [phase6-dev.md](phase6-dev.md).
3. Propose `email.send` and `discord.post` from chat → Approve + PIN → confirm delivery.
4. Start the supervised 2-week trial (persona plain).

## Typed speak-replies

If silence still reproduces after R2: check Settings → Speak typed replies, gesture-unlock AudioContext, and that atlas-ui armed a speaker for the device ([voice-dev.md](voice-dev.md)).

## Done when

Seven clean overnight nights; email/Discord writes with Approve+PIN on Pi; digest panel shows overnight notes.
