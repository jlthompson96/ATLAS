# Runbook: your portfolio in the HUD, on your Mac

Source: PLAN §2.16 (D20 Fidelity CSV, D21 encryption, D22 decoys, D23 percentages), proposal [2026-11-29-market-socket](../../contracts/proposals/2026-11-29-market-socket.md) (services.md 1.7.0). Code: `backend/atlas/integrations/market/portfolio/`, `backend/atlas/core/portfolio_answer.py`.

ATLAS reads your holdings from a Fidelity **Positions** export, keeps them in one encrypted file, values them with the market quotes it already fetches, and shows them in the Portfolio panel. It is read-only: no broker login, no trading.

## Privacy rules (read once)

- **Run these commands in your own terminal.** Never paste the CSV, its rows, or the commands' output into a chat, an issue or a Claude Code session. Column names are fine; account numbers, symbols and quantities are not.
- The CSV is read where you saved it and never copied. Delete it from Downloads when you're done.
- The encrypted file is `backend/.atlas-dev/portfolio.atlas` on the Mac (`/var/lib/atlas/market/` on the Pi). It's gitignored twice over (`.atlas-dev/` and `portfolio*.atlas`).
- The passphrase can't be recovered. Losing it means a fresh `init` and a new import from Fidelity, nothing worse.

## One-time setup

```sh
cd backend
.venv/bin/python -m atlas.integrations.market.portfolio init --dir .atlas-dev      # choose a passphrase (12+ characters)
```

## Import (whenever your positions change)

In Fidelity: Accounts & Trade → Portfolio → Positions → Download (CSV). Then:

```sh
.venv/bin/python -m atlas.integrations.market.portfolio import ~/Downloads/Portfolio_Positions_*.csv --dir .atlas-dev --dry-run
.venv/bin/python -m atlas.integrations.market.portfolio import ~/Downloads/Portfolio_Positions_*.csv --dir .atlas-dev
.venv/bin/python -m atlas.integrations.market.portfolio show --dir .atlas-dev
```

- `--dry-run` only parses and prints a summary. Use it first: the column names were written from Fidelity's usual export and haven't been checked against yours yet. If it says `missing column(s): …`, tell me **only the column names** it lists and the header line's names, never data.
- The real import shows what changed (accounts masked as `…1234`) and asks before saving.
- **A simple holdings list works too:** columns `Symbol`, `Quantity`, `Average Cost` (per share; also `Avg Cost`, `Cost Per Share`), `Description` optional, any order. It becomes one account, "Holdings". Several rows of one symbol (lots) are merged; cost basis is quantity × average cost. Stocks and ETFs are valued at your average cost until the first market round prices them (the panel doesn't flag that yet: it needs a contract field). Mutual funds are skipped (the list has no NAV for them; Fidelity's export does). A `SPAXX**`, `CASH` or `USD` row counts as cash, its Quantity being the amount.
- What's tracked: stocks and ETFs (live prices), mutual funds (at the NAV in the export, labelled "NAV as of"), and the money-market core position (`SPAXX**` etc., as cash). Options, bonds, CDs and anything else are listed as skipped.
- The import also adds your stocks and ETFs to the market request set (`market.json`, `extra`). That one unlabelled list also holds this install's decoys: 25 to 40 symbols drawn at random, once, from a public pool of about 340 well-known names. Neither the card nor the public repository says which entries are decoys, so Twelve Data and anyone holding the card see one fixed set (D22). Your holdings are never shown in the Markets panel. Symbols only, never amounts. Nothing is removed when you sell, so the request set never changes in a way that reveals a sale.
- Residual risk: a holding outside the pool (a small cap, say) can be singled out by subtracting the public pool. The pool is broad to keep that rare.

### From the HUD (after the first import)

Once the portfolio exists and is unlocked, you can import from the HUD instead (events.v1 1.4.0). This is the path on the Pi, so the raw CSV never has to be copied there.

1. In the Portfolio panel, press **Import CSV…** or drop the file onto the dashed box. It's there only on a device that may unlock the portfolio, while it's unlocked and you're not in privacy mode.
2. A preview opens: what changes per position (accounts masked `…1234`, quantities now → after), how many stay the same, and any rows left out (options, bonds, …). Nothing is saved yet.
3. **Save** asks for your PIN (the same step-up as approvals), then saves. **Discard** forgets it. A preview expires after 10 minutes.

- The file is read by the browser and sent over the HUD's encrypted connection to atlas-market only (never atlas-core, never the model). It's held in memory while it's parsed and never logged or written anywhere except the encrypted portfolio file.
- The preview goes only to the device that sent the file, and never while it's in privacy mode (turning privacy on closes it).
- Your alert rules stay; new holdings join the request set exactly as with the terminal import.
- At most 10 imports in 10 minutes.
- Against the mock server (`python -m atlas.ui_server.mock`), unlock with `atlas-mock`, then any CSV with `Symbol` and `Quantity` in its first line gives a canned preview; Save takes the PIN `0000`.

## Use it

Start the dev server as usual (with markets on, so prices are live):

```sh
.venv/bin/python -m atlas.ui_server.dev --voice --backend lmstudio --base-url http://127.0.0.1:1234 \
  --model google/gemma-4-e4b --reasoning-effort none --no-hostd
```

It prints `Portfolio: locked; unlock it in the HUD's Portfolio panel.` In the HUD, type the passphrase into the Portfolio panel. It stays unlocked until the dev server stops.

- **Panel:** total value, day change, total gain (where Fidelity gave a cost basis), top movers with weights. The figures refresh with every market round (every 30 min while the market is open).
- **Restarting the dev server costs no market credits** when the last round is still current: the last quotes, today's credit count and the time of the last provider call are kept in `.atlas-dev/market-cache.json` (0600), shown again at start, and the next round runs when it is due. A new holding or a close since the last round still starts a round at once. The free Twelve Data plan allows 800 credits a day and one round costs one per requested symbol (watchlist, holdings and decoys, about 48 here); before this cache every restart spent a full round.
- **View all holdings:** the button under the panel opens every position (quantity, price, value, weight, day change, cost basis, gain), sortable by any column, with the panel's totals. Positions not priced live yet are marked ("at cost", "export price"; funds show "NAV"): their gain and day change stay at 0 until the next market round while the market is open. Never shown on the kiosk; hidden in privacy mode (events.v1 1.5.0).
- **Locked before the close:** on a trading day, if the portfolio is locked in the 30 minutes before that day's close (13:00 on early-close days), atlas-market raises a yellow `PORTFOLIO_LOCKED` alert in the HUD: "Portfolio is locked: unlock it to record today's close." Once a day; unlocking hides it. Nothing is raised after the close (services.md 1.16.0; `atlas/integrations/market/lock_alert.py`). The dev server raises it the same way.
- **Value over time:** after each trading day's close, the portfolio's total value (and cost basis) is saved as one point inside the encrypted file: one small write a day, and only while it's unlocked (locked days are gaps; a weekend start records the Friday it missed; imports keep it). The panel shows a line of the last 30 closes and now; View all has a chart with 1M / 3M / 1Y / All and the change over the range. Never on the kiosk, hidden in privacy mode (events.v1 1.6.0).
- **Privacy mode:** the panel shows only the day change in %, never amounts.
- **Ask, quick:** "how's my portfolio?" / "how are my investments doing today?" (typed or spoken) is answered on the spot from the figures, in **percentages only** (D23), without the model.
- **Ask, anything else:** "which holding is my biggest?", "did any of my stocks go down today?", "how is NVDA doing in my portfolio?" go to the model with the read-only `get_portfolio` tool. ATLAS computes every figure; the model only words them.
  - **Dollar amounts appear only when your own words ask for one** ("how much", "worth", "value", "dollars", "balance"). That is decided in code from what you typed or said, so an email or web page can't turn amounts on, and the model can't either. Privacy mode still hides the reply on screens and in speech.
  - Background (unattended) runs never get the tool, and there is no trading tool at all.
  - The figures the tool uses are per symbol, never per account; they go from atlas-market to atlas-core's memory only (`portfolio.figures`), never to the HUD or to disk.
- **Wrong passphrase:** after 5 wrong tries, unlocking is refused for 5 minutes (enforced in atlas-market, which holds the key).
- The kiosk can't unlock (§4.5).

## Alerts

Out of the box, **every stock and ETF you hold raises an alert when it moves 5% or more in a day** (up or down). Change that, or add your own rules, in the Portfolio panel's **Alerts** section while the portfolio is unlocked (no PIN; not on the kiosk or in privacy mode; at most 30 changes in 10 minutes), or in your terminal (each command asks for the passphrase). Either way the rules are stored inside the encrypted file, since they say what you hold and watch:

```sh
cd backend
P=".venv/bin/python -m atlas.integrations.market.portfolio"
$P alerts --dir .atlas-dev                                 # list
$P alerts --dir .atlas-dev add NVDA --move 3                # NVDA ±3% in a day (replaces the default for NVDA)
$P alerts --dir .atlas-dev add SPY --below 500              # a price level; a symbol you don't hold is fine
$P alerts --dir .atlas-dev add QQQ --above 550
$P alerts --dir .atlas-dev remove r2                        # ids from the list
$P alerts --dir .atlas-dev default 4                        # the rule for every holding; `default off` turns it off
```

- **When it takes effect:** a HUD change at once. A terminal change while the server has the portfolio unlocked makes the server lock it at its next save (it never writes over a file changed behind its back): unlock again to pick the change up. The same goes for a terminal `import` or `passwd`. A re-import keeps your rules.
- **A symbol you don't hold** is added to the market request set, mixed in with the decoys like your holdings (D22), and never shown in the Markets panel.
- **When an alert fires:** it appears in the Portfolio panel (today's alerts, newest 10), the HUD plays a short two-note chime once per alert (only after you've clicked or tapped the page once; browsers block sound before that), and at your next turn, typed or spoken, ATLAS says it first: "Portfolio alert, sir. NVDA: Up 6.21% today (your ±3% alert)." Each alert is mentioned once, even if that turn came from a device in privacy mode (which withholds it): the panel still lists it.
- **What alerts say:** percentages, and for price levels the symbol's public price. Never quantities, values or account numbers. In privacy mode the panel hides them, there's no chime, and the spoken notice is withheld like any reply.
- **When they fire:** each rule at most once a day, and only on a quote from today (US Eastern), so Friday's last price can't alert on Saturday. A price-level rule has to come back across its level before it can fire again. Funds and cash never alert (one price a day, from the export).
- **Alerts never do anything.** No trades, no messages; there are no such tools.
- State is in memory: a restart can repeat that day's alerts once. The list starts empty each day.

## How it's protected

| What | How |
|---|---|
| The file on disk | AES-256-GCM; key from Argon2id (t=3, 64 MiB, p=4) over your passphrase; header authenticated, KDF parameters bounds-checked before use; fresh nonce per write; written atomically, 0600 |
| The key | In atlas-market's memory only; overwritten on lock |
| The passphrase | HUD → atlas-ui (TLS) → `market.sock` → atlas-market. Never through atlas-core, never to the model, never logged (`x-atlas-sensitive`) |
| The figures | Computed in `Decimal` in atlas-market; published as a `secret` panel that atlas-ui redacts per device |
| The provider | Holdings mixed into this install's random decoys in one unlabelled list, the same set every poll; the poller refuses to run without at least 25 (D22) |
| Alerts | Rules inside the encrypted file; messages carry percentages and public prices only; the HUD chime and the spoken notice follow privacy mode. Atlas-core speaks atlas-market's alert text (validated against events.v1, at most 3 × 120 characters): a compromised atlas-market could make ATLAS say a short sentence, but that text never reaches the model or any action |

## Not done yet

- Checking the importer against your real export (`--dry-run` on your Mac), then a redacted fixture from it (CLAUDE.md: no account numbers, no real quantities).
- Activity/history import (dividends, trades) and the transaction ledger; positions are a snapshot per import for now.
- The first `init` stays a terminal step (choosing the passphrase).
- A whole-portfolio rule ("down 2% today").
- On the Pi: atlas-market as a service with its runtime lock (a `market` extra: `cryptography`, `argon2-cffi`), unit and `market.sock`. The unit's `MemoryMax=192M` follows §3.1's 160 MB budget (about 100 MB peak while unlocking, measured on the Mac): measure it in the VM and on the Pi.
- On the Pi, run the CLI as the service user (`sudo -u atlas-market ...`; it refuses a state directory owned by someone else) and copy the CSV to tmpfs (`/run/user/...` or `/dev/shm`), never to the card (it warns otherwise).
- Twelve Data's display terms for the free tier (D19) are still to confirm.
