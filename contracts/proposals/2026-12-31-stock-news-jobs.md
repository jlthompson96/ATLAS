# Proposal: stock news jobs, and plain refusals for jobs ATLAS cannot do

- **Date:** 2026-12-31
- **Contracts:** events.v1 MINOR **1.25.0** (from 1.24.0), services.md MINOR **1.25.0** (from 1.24.1), the Jobs rule in `contracts/README.md`, and an amendment to [ADR 0001](../../docs/adr/0001-privilege-model.md) (research exception).
- **Affected:** atlas-core, atlas-research, atlas-egress, atlas-ui and the HUD. No change to atlas-executor, atlas-discord or atlas-market. No new service, credential or egress host.
- **Status:** Draft. Needs the owner's approval before any code. The atlas-egress part also needs the reviewer agent.

## Why

On 2026-12-31 the owner asked twice for a daily 9:00 job that posts news about their stocks to Discord:

- "create a job every morning to post news…" got the generic "tell me what and when" help, although both were given.
- Without "create a job", the request reached the model, which answered that schedules need an interval of 60 minutes or more. That is wrong for a daily job.

Accepting the wording would not have been enough. A scheduled job has no web search and no portfolio access, search has no date limit, and an approval card expires after 60 minutes.

## What the owner gets

"Every weekday at 9, post news about AAPL and MSFT to Discord."

1. ATLAS repeats the tickers, the schedule and the destination. The owner approves the job once, with the PIN, in Settings → Jobs.
2. At 9:00 ATLAS wakes the desktop if needed and researches each ticker. The post is ready some minutes later, not at 9:00 exactly.
3. A card shows the exact post. **Nothing is sent until the owner approves that card with the PIN, every time.**

## Decisions for the owner

| # | Question | Recommendation |
|---|---|---|
| 1 | The tickers go to the search engines (Brave, Bing, Google CSE, Wikipedia) from the home address on every run. The market-data watchlist hides holdings among decoys (D22); these searches do not. Accept that for tickers named in a job? | Yes. Only tickers the owner names are searched, and the job never reads the portfolio. |
| 2 | How long should a news card wait for approval? Today every card lasts 60 minutes. | 4 hours, for news cards only, so a 9:00 post can be approved until about 13:00. |

## Change

**1. A `news` job.**

- It has 1 to 5 tickers and a destination: `discord` (the one allowlisted channel) or `hud` (a notice, no card).
- Code parses it from the owner's words. The model fallback cannot create one.
- Tickers must be written as symbols (`AAPL`, `BRK.B`). "My stocks" is refused with a line asking for tickers. Company names are not guessed.
- Approval, PIN, pause, caps, kiosk and privacy rules are those of the other jobs. Editing the text parses it again; an edit that no longer parses is refused.

**2. The run is code, not the planner.**

- atlas-core queues one unattended research task per ticker, one at a time, with the fixed question "`<TICKER>` stock news". The whole run is stopped after 30 minutes. Wake and retry rules are those of briefings.
- The planner is not called and the `unattended` registry does not change: no search tool, no portfolio, no write tool (UW-1).

**3. Only recent results.**

- `research.enqueue` on `core.sock` and the search call on `egress-research.sock` gain an optional `recency` (`day` or `week`). atlas-egress passes it to SearXNG as `time_range`. Without it, search behaves as today.
- News jobs use `day`, then `week` once if `day` finds nothing. The post says which was used.

**4. The post is a fixed template.**

- For each ticker: the cited summary, cut at a sentence, and one source link. Links do not unfurl, and mentions stay disabled. The post fits Discord's 2,000 characters.
- A ticker with no usable result says "No recent news found". If no ticker has any, there is no card, only a HUD notice.
- The card is marked as untrusted content from an unattended run (`tainted_args`, `unattended_origin`).
- **ADR 0001 amendment:** a research summary may be placed in a `discord.post` payload by this template. It still never enters the planner, memory or history.

**5. Plain refusals.**

- A request with a schedule and a task ATLAS cannot run gets a direct answer, without the model: "I can't schedule that. I can do reminders, briefings, and news about tickers you name."

## Contract edits

- **events.v1 1.25.0:** `Job.kind` and `JobNotice.kind` gain `news`. `Job` gains optional `tickers` and `deliver`, required when `kind` is `news`. The longer card uses the existing `expires_at`.
- **services.md 1.25.0:** the optional `recency` on `research.enqueue` and on the research search call.
- **README:** the Jobs rule describes `news`.

## Tests

- Parsing: tickers, schedules and destinations; "my stocks", company names and six tickers are refused; both of the owner's original phrases get a useful answer without the model.
- The unattended tool list is unchanged. A news run makes no planner call and reads no portfolio figures.
- Page text containing instructions, mentions or links cannot change the channel, the tickers or the template, and nothing is sent without an approval.
- Search queries contain only the approved tickers and the fixed words (PT-14).
- `recency` accepts only its two values at both sockets.
- The card lasts 4 hours; other cards still last 60 minutes. A failed wake, no results and the 30-minute stop each give a notice.

## Limits

- **Check first:** whether the engines honour the date limit through our SearXNG. If they do not, stop and choose a news source instead, because old articles would look like today's news.
- Summaries come from a small model. Citations are checked, but the owner should read the post before approving it.
- Cards are kept in memory, so a restart or deploy drops a waiting card. The next run makes a new one.
- Market holidays are not skipped.

## Alternatives considered

- **Give unattended jobs a search tool.** More flexible, but the model would write its own queries with nobody watching, next to mail and memory tools.
- **Read the tickers from the portfolio.** Convenient, but it sends the real holdings to search engines and fails while the portfolio is locked, which is the case after every deploy.
- **Post without approval.** Breaks the rule that nothing is sent without a person approving it.
- **A financial news API.** Better dates and coverage, but needs a new provider, credential and egress host. This is the fallback if the date limit does not work.
