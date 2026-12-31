# Proposal: stock news jobs

- **Date:** 2026-12-31 (revision 2, same day)
- **Contracts:** events.v1 MINOR **1.25.0** (from 1.24.0), services.md MINOR **1.25.0** (from 1.24.1), and the Jobs rule in `contracts/README.md`.
- **Affected:** atlas-core, atlas-mcp, the atlas-egress allowlist, atlas-ui and the HUD. No change to atlas-research, atlas-search, atlas-executor, atlas-discord or atlas-market. No new service or credential. **One new egress host.**
- **Status:** Approved by the owner 2026-12-31 (revision 2, both decisions). Two changes while it was built are listed under "As built".

## Why

The owner asked for a daily 9:00 job that posts news about their stocks to Discord. Jobs have no news source and no portfolio access, and an approval card expires after 60 minutes.

## Why not web search

Revision 1 used web search with a date limit. It was tested on 2026-12-31, on the Mac over the home connection, with the pinned SearXNG image and the example tickers AAPL, MSFT and KO:

| Source | Result |
|---|---|
| Current engines, limit of a day or a week | Only Google CSE answered. It returned mostly quote pages, which change daily. No result carried a date. |
| Bing News | Connection error |
| Brave News | Too many requests |
| Reuters | HTTP error |
| Google News | Results without dates; none with the limit on |
| Yahoo Finance ticker feed (RSS) | 20 dated items per ticker, all under 7 days old. Under 24 hours: 20, 20 and 9. |
| Nasdaq ticker feed (RSS) | Timed out |

## What the owner gets

"Every weekday at 9, post news about AAPL and MSFT to Discord."

1. ATLAS repeats the tickers, the schedule and the destination. The owner approves the job once, with the PIN, in Settings → Jobs.
2. At 9:00 ATLAS reads each ticker's feed and builds a post of recent headlines with their source, age and link. It uses no model and does not wake the desktop.
3. A card shows the exact post. **Nothing is sent until the owner approves that card with the PIN, every time.**

## Decisions for the owner

| # | Question | Recommendation |
|---|---|---|
| 1 | Allow the Pi to contact `feeds.finance.yahoo.com`? Yahoo would see the tickers named in the job, from the home address, on every run. The search engines would not. | Yes |
| 2 | News cards wait 4 hours for approval instead of 60 minutes. | Yes (approved in revision 1) |

## Change

**1. A `news` job.** It has 1 to 5 tickers and a destination: `discord` (the one allowlisted channel) or `hud` (a notice, no card). Code parses it from the owner's words; the model fallback cannot create one. Tickers are written as symbols (`AAPL`, `BRK.B`). "My stocks" gets a line asking for tickers, and company names are not guessed. Approval, pause, caps, kiosk and privacy rules are those of the other jobs. An edit is parsed again, and refused if it no longer parses.

**2. The feed.** atlas-core asks atlas-mcp for `news.headlines` with one ticker. atlas-mcp fetches one fixed URL on `feeds.finance.yahoo.com` through atlas-egress. Only the ticker varies, and both services check it against the same pattern. No redirects, a size limit, and any feed with a DTD or entity is refused. atlas-mcp returns at most 10 items: title, link, source host and time.

**3. The post is a fixed template in atlas-core.**

- Up to 3 headlines per ticker from the last 24 hours, or since Friday's run on a Monday weekday job. Headlines that name the ticker come first. Items without a valid date are dropped.
- Titles are untrusted text: cleaned, cut to length, with Markdown and mentions made inert. Links are `https` only and do not unfurl. The post fits Discord's 2,000 characters.
- A ticker with nothing recent says "No recent headlines". If no ticker has any, there is no card, only a HUD notice.
- The card is marked as untrusted content from an unattended run (`tainted_args`, `unattended_origin`).
- Headlines never reach the planner, memory or history. The planner is not called and the `unattended` registry does not change (UW-1).

## Contract edits

- **events.v1 1.25.0:** `Job.kind` and `JobNotice.kind` gain `news`. `Job` gains `tickers` and `deliver`, present when `kind` is `news`. The longer card uses the existing `expires_at`.
- **services.md 1.25.0:** `mcp.sock` gains `news.headlines` for atlas-core. The atlas-mcp egress row gains `feeds.finance.yahoo.com`.
- **README:** the Jobs rule describes `news`.

## Implementation notes

- The jobs table on the Pi has a `CHECK` that allows only `reminder` and `briefing`. It must be rebuilt in one transaction that keeps every existing job.
- Verify on the Pi that the feed answers through atlas-egress before relying on it.
- The egress allowlist may need more than a normal release to apply. Check that first and tell the owner if it needs a maintenance window.

## Tests

- Parsing of tickers, schedules and destinations. "My stocks", company names and six tickers are refused.
- The migration keeps existing jobs, and running it twice is harmless.
- Hostile feeds: mentions, Markdown links, control characters, entities, huge bodies, redirects, bad and future dates.
- A feed cannot change the channel, the tickers or the template, and nothing is sent without an approval.
- Requests carry only an approved ticker. The unattended tool list is unchanged, and a run makes no model call, no wake and no portfolio read.
- News cards last 4 hours; other cards still last 60 minutes.

## Limits

- The feed is a public Yahoo service with no promise that it stays available. If it stops, the job says it could not run. Its terms should be read before the code is merged.
- Yahoo includes loosely related articles, and code can only prefer headlines that name the ticker.
- These are headlines, not summaries.
- Cards are kept in memory, so a restart or deploy drops a waiting card. Market holidays are not skipped.

## Alternatives considered

- **A financial news API with a key.** Clearer terms, but a new account and credential.
- **Summaries by the model.** Needs the desktop awake and page fetches that news sites often block. Could be added later.
- **Read the tickers from the portfolio.** It would send the real holdings out, and it fails while the portfolio is locked, as after every deploy.
- **Post without approval.** Breaks the rule that nothing is sent without a person approving it.

## As built

Two differences from the approved text:

- **Discord only.** The `hud` destination and the `deliver` field are left out. Yahoo's feed terms ask for a link to the full article, and a HUD notice is 200 characters of plain text without links.
- **Titles are not cut.** The terms also ask that feed content is not modified. A title that is too long, or that contains a link or control characters, is dropped. Markdown is escaped, so a title reads as Yahoo wrote it. The post ends with "Headlines from Yahoo Finance."

Yahoo's general terms separately bar collecting data "using any automated means" without permission. How that applies to its RSS feeds is not stated, and only part of the terms could be read.

**Rolling back.** An older release opens the new table without losing a job, but its Jobs tab stays empty while a `news` job exists, and it would treat an active one as a reminder. Delete news jobs before going back to release 36 or earlier.
