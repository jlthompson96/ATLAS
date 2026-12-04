# Portfolio Discord digest

## Automatic (preferred)

Weekdays at **18:00 America/New_York**, ATLAS formats holdings from `portfolio.figures` into a short post and **proposes** `discord.post`. Nothing sends until you Approve + PIN. A locked portfolio skips that day's slot. `--portfolio-digest` without `--discord-post` refuses to start. Code: `atlas/integrations/market/portfolio/digest_schedule.py`.

```sh
.venv/bin/python -m atlas.ui_server.dev \
  --discord-post --discord-notify --portfolio-digest \
  ...
```

Template (no model):

```text
**Portfolio digest — {weekday} {YYYY-MM-DD} ET**
Today: {±pct}%
Overall: {±pct}%
Top movers:
• SYMBOL: {±pct}%, wt {w}%
…
```

## Blanket interactive prompt

Paste into the HUD when you want a one-off post through the planner (same structure; still Approve + PIN):

```text
Post today's portfolio digest to Discord. Use get_portfolio (summary + holdings). Do not ask which channel. Call propose_action once with kind discord.post and this structure filled from the figures (percentages OK; include dollar amounts only if I asked for value/worth/dollars):
1) Title line: Portfolio digest — {weekday} {YYYY-MM-DD} ET
2) Today: {day_change_pct}% ({day_change} USD if amounts allowed)
3) Overall: {total_gain_pct}% ({total_value} USD if amounts allowed)
4) Top movers today (up to 5 by |day_change_pct|): SYMBOL ±pct (weight %)
5) One short closing line if alerts fired; otherwise omit.
Keep it under 1500 characters. Then stop — HUD approval is the confirmation.
```

Same string lives in code as `atlas.integrations.market.portfolio.digest.BLANKET_PROMPT`.
