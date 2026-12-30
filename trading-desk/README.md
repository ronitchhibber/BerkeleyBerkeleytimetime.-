# Trading desk

Six Grok Bot templates for a day-trading research desk, plus a Python bot that trades from the desk's morning brief under hard, code-enforced risk limits.

It lives in its own folder and shares nothing with the Berkeleytime app in the rest of this repository.

**Status, plainly.** The bot runs end to end offline and has 239 passing tests. It has been replayed over recent real 5-minute bars with simulated fills (see Part 3 and `lab/REPORT.md`); it has not been run against the xAI API or an Alpaca account. The strategies are standard textbook setups, and on the real sessions tested so far their results are not distinguishable from chance. Treat it as a paper-trading system until your own results say otherwise. Nothing here is financial advice.

## Quick start (no keys needed)

Needs Python 3.11+, no packages. Run it from this folder as below, or `pip install -e .` to get a `desk` command (use `-e`: the templates are read from this source tree).

```bash
cd trading-desk
python -m desk templates list          # the six seats, their skills and schedules
python -m desk brief                   # run all six seats once, print the morning brief
python -m desk backtest --days 60      # simulate 60 sessions
python -m pytest -q                    # tests (pip install pytest)
```

With no API keys the seats run on an offline rules-only stand-in ("mock" brain) and the data is a seeded random walk. That exercises every code path, and a correct backtest on it should lose roughly its trading costs, which it does. It says nothing about real markets.

## Part 1: the six Grok Bot templates

`templates/` holds one file per seat plus `DESK_RULES.md`, which every seat receives.

| # | Seat | Job | Hands off |
|---|---|---|---|
| 1 | Market Scanner | Which liquid names are in play; what kind of day it is | `01-scan.json` |
| 2 | Catalyst Analyst | Why each name is moving, from primary sources, graded A-D | `02-catalysts.json` |
| 3 | Sentiment Tracker | Crowd tone and crowding on X, Reddit, Stocktwits | `03-sentiment.json` |
| 4 | Setup Analyst | Per name: allowed direction and allowed setups | `04-plans.json` |
| 5 | Risk Manager | Approve, shrink or veto each plan and each ticket | `05-risk.json` |
| 6 | Desk Lead | Cross-check the five files, publish the brief; review the day after the close | `brief.json`, `07-review.json` |

Each template bundles what a Grok Bot template is described as holding: a job, standing instructions, memory seeds, named skills with a JSON output contract, plain-language routines (staggered 7:00-9:25 AM ET so each seat runs after the one it reads from), allowed and forbidden tools, and the shared-workspace files it reads and writes. No seat is allowed a brokerage login, and the Risk Manager's veto is final.

**Install them in Grok Bot**

```bash
python -m desk templates export --out grok-bot-setup
```

That writes seven text files. For each seat, create a Bot and paste its file as the first message; it contains the job, rules, instructions, skills and routines, and asks the Bot to confirm them back. Put the symbols you allow in `desk/universe.json` in the shared workspace.

**Use the same templates through the API.** The bot loads the same files and runs each seat as a model call (`XAI_API_KEY` set), feeding it bars and headlines itself. Either route ends in the same `brief.json`:

- hosted desk: download the Desk Lead's `brief.json` and run `python -m desk run --brief brief.json`
- API: `python -m desk run` runs the six seats itself after the first bar of the session

The hosted Bots can browse, read filings and search X. Through the API the seats see only what the bot hands them (prices, volume, Alpaca headlines), and say "unknown" for the rest; in particular the Sentiment Tracker has no social data there.

## Part 2: the day-trading bot

```
bars ─► strategies propose ─► brief filter ─► hard risk check ─► ticket gate ─► bracket order
        (ORB, VWAP pullback)   (seat 6)        (code)             (seat 5)       (stop + target attached)
```

**Setups** (5-minute bars, long and short):

- `orb`: first close outside the opening 15 minutes' range, on above-average volume, on the right side of VWAP, before 11:30.
- `vwap_pullback`: in a trend, a pullback into VWAP / 20-EMA that closes back through the 9-EMA, 10:00-15:00.

Every trade is a bracket: stop sized off the setup and intraday ATR, target at 2R. Both legs are placed with the entry and are not moved afterwards, so the backtest and the broker do the same thing.

**Hard limits** (defaults; `desk.example.toml` lists every setting):

| Limit | Default |
|---|---|
| Risk per trade | 0.5% of equity |
| Max position | 25% of equity |
| Max daily loss | 2%, then halt and flatten |
| Trades per day / open at once | 6 / 3 |
| Consecutive losses | 3, then done for the day |
| Entries | 09:35-15:30 ET; flat by 15:55; nothing overnight |
| Minimums | $5 price, $20M average daily dollar volume, 1.5 reward:risk |

**What the models can and cannot do.** Model output is treated as untrusted input. A seat can veto a name, restrict direction or setups, or shrink size (multiplier clamped to 0-1). It cannot raise size, widen a stop, add a symbol, add a trade past the cap, overturn a Risk Manager veto, or trade after a halt; those are enforced in `desk/risk.py` and `desk/research.py`, with tests for a model that tries each one. If a model call fails, the desk stands down for the day (`on_failure = "rules_only"` trades the setups without research instead).

**Kill switch.** Create the file `workspace/HALT` and the bot stops opening trades and flattens. In a live session the kill switch and the daily loss limit are checked on every poll (about every 15 seconds), not only when a bar arrives.

**Staying alive and getting flat.** A failed data, broker or model call is logged and the session loop carries on, since stopping would leave positions unattended. Order submissions are never retried blindly: after an unclear failure the bot asks Alpaca whether the order exists. A flatten cancels all orders, closes all positions in the account, then re-reads the account and keeps retrying until it is empty; if the session ends without that confirmation the log says so in capitals. The daily loss limit is measured from the previous close, so restarting mid-day does not reset it.

### Modes

| Command | Data | Orders |
|---|---|---|
| `desk backtest` | synthetic or CSV | simulated |
| `desk run --mode shadow` | live (Alpaca) | simulated, nothing sent |
| `desk run --mode paper` | live (Alpaca) | Alpaca paper account |
| `desk run --mode live --confirm-live` | live (Alpaca) | real money |

Live mode refuses to start unless `DESK_LIVE_TRADING=I_UNDERSTAND_THE_RISK` is set **and** `--confirm-live` is passed. `python -m desk flatten` cancels all orders and closes all positions at Alpaca, and reports `NOT FLAT` if any remain.

Suggested path: backtest on real bars, then shadow for a couple of weeks, then paper, and only then consider live with small size.

```bash
cp .env.example .env            # add keys
python -m desk doctor           # checks templates, model access, Alpaca account
python -m desk fetch --start 2026-09-01 --end 2026-11-28 --out data/bars.csv
python -m desk backtest --source csv --csv data/bars.csv
python -m desk run --mode shadow
```

`run` trades one session and exits; start it before the open from cron or a scheduler on weekdays.

### Brains

| `--llm` | What runs the seats | Needs |
|---|---|---|
| `mock` | offline rules, same JSON contracts | nothing |
| `xai` | Grok via the xAI API | `XAI_API_KEY`; set `XAI_MODEL` to an id from `desk doctor` |
| `anthropic` | Claude (`claude-opus-5-5`) via the Anthropic SDK | `pip install anthropic`, `ant auth login` or `ANTHROPIC_API_KEY` |
| `auto` (default) | xai if its key is set, else anthropic, else mock | |

A live session makes six model calls for the brief, one per trade ticket, and one for the close review. The Claude adapter enables server-side refusal fallbacks.

Backtests use the mock brain by default on purpose: a real model asked about a past date may know what happened next, so its backtest result would be meaningless.

## Part 3: the lab (test, re-tune, forward test, repeat)

```bash
python -m desk lab        # needs network access to query1/query2.finance.yahoo.com; no API key
```

One run does three things on the last ~60 sessions of real 5-minute bars (Yahoo Finance, the most it serves):

1. **Replays 45 settings variants** through the same engine with simulated fills: which setups are on, long/short/both, 1.5R/2R/3R targets, 15- or 30-minute opening range.
2. **Scores the forward test.** The settings locked by the previous run are scored on each session that has closed since, and the result is appended to `lab/ledger.jsonl`. Rows are never rewritten.
3. **Re-tunes.** It picks the settings with the steadiest daily returns over the trailing 20 sessions, keeps the current pick unless a challenger is clearly better, stands aside if nothing made money, and writes the choice to `lab/champion.json` for the next session.

`lab/REPORT.md` is regenerated each run: the last 30 sessions for the defaults, for nightly re-tuning, and for the best-in-hindsight variant; whether recent winners kept winning; the locked settings; and the ledger.

How to read it:

- A ledger row is `forward` only when its settings were written down before that session opened. Committing `lab/` after each run makes that checkable from git history. `walkforward` rows were reconstructed afterwards under the same rule.
- `t` is how many standard errors the average day is from zero. Below about 2 is chance. With 45 variants tried, the luckiest one reaches about 2.8 with no edge at all.
- The report compares re-tuning against leaving the defaults alone on the same days. If re-tuning does not win that comparison in the forward rows, it is curve-fitting.
- Yahoo revises a session's bars after the close, mostly volumes, which moves VWAP and the volume filters. A forward row is written about forty minutes after the bell, so it is scored on provisional bars, and the same session replayed a day later can take different trades. Each forward session is therefore scored a second time, with the settings (or track) that were locked for it, once a later session exists in the data. The second score goes to `lab/settled.jsonl` and is shown next to the first in the report; neither file is ever rewritten. Where the two disagree, trust the settled one: it uses the same bars as every backtest here. Neither is exactly what a live feed showed at the time; a broker's own data (Alpaca) removes the question. Each download also reports how much the previous download's latest session changed.
- Sixty sessions is too little to establish or rule out a small edge. More history (Alpaca serves years of 5-minute bars with a free key: `desk fetch`, then `desk lab --csv`) helps more than more tuning.

The lab does not send orders and does not change what `desk run` trades; `lab/champion.json` is a record, not a live config.

### New strategies: test, hold data back, forward-test the survivors

```bash
python -m desk experiment --list
python -m desk experiment late_momentum --params '{"reverse": true}' --hypothesis "why this should work"
python -m desk experiment --retire late_momentum-E009 --reason "forward record negative"
```

Research strategies live in `desk/playbook.py` and are switched on with `strategy.experimental`. One experiment is one strategy, one set of parameters and a written hypothesis:

1. **Design window** (all but the latest 20 sessions). The idea is replayed with every signal taken, so the result measures the signals and not which three positions were open. Gate: at least 20 trades, positive average R, and a day-level t of at least 1.
2. **Held-back sessions.** Read only if the design gate is cleared. Gate: at least 8 trades and positive average R.
3. **Forward test.** A survivor becomes a track in `lab/tracks.json`. Every `desk lab` run trades each active track under the default hard limits over sessions that opened after it was registered, and appends to `lab/tracks_ledger.jsonl`.

4. **Long-history check** (`python -m desk history`). A track that picks its trades at the open from daily information (`overnight_tug`, `daily_reversal`) has that choice replayed on ten years of daily bars from Yahoo: same rule and parameters, in at the open, out at the close, slippage off both ends, and nothing from the 5-minute window onwards. It checks the signal's direction, not the strategy (no stop or target), and it promotes and retires nothing; the result is written to `lab/history.json` and shown in the report. A signal counts as supported only with a positive net average, a day-level t of 2 or more, and a positive average in most calendar years.

Eight of the playbook's strategies (`abcd`, `orb5_vwap`, `parabolic_reversal`, `lightning_bolt`, `mountain_pass`, `vwap_false_break`, `vwap_reversal`, `red_to_green`) restate setups from the Bear Bull Traders course material (the TradeBook of August 2022 and Andrew Aziz's class decks) as rules on 5-minute bars. The course trades them by eye, on 1-minute entries, in small and mid-cap stocks with news; here they run mechanically on a fixed list of large caps, with relative volume above 100% standing in for a "stock in play". Each docstring says which numbers are the course's and which are choices made here. Fallen Angel, Extreme Reversal and the high-of-day dollar-level break need pre-market, 1-minute or order-book data and are not coded; the course's VWAP moving-average trend trade is what the default VWAP pullback already does.

Every experiment is appended to `lab/experiments.jsonl`, pass or fail, and shown in the report, so the number of ideas tried stays visible. Both gates are deliberately easy to clear: about half of worthless ideas that reach the holdout will pass it by chance, and repeated looks at the same 20 sessions wear the holdout out. Promotion means "worth watching", and only the forward rows are evidence.

## Things to know before trusting it

- **Unverified integrations.** The Alpaca and xAI clients are tested against request and response shapes taken from their documentation, not the live services. Run `desk doctor`, then shadow mode, before anything else. `XAI_MODEL` defaults to `grok-4.7`, taken from xAI's documentation examples; confirm it with `desk doctor`.
- **Template format.** The Notion page that prompted this could not be read from the build environment, and neither could xAI's Grok Bot docs. The seat structure follows the publicly described six-bot Grok research desk (filings, earnings, sentiment, insider, sector, synthesizer) reworked for intraday trading, and the template fields follow third-party descriptions of Grok Bot templates. Adjust the wording if the product's setup flow differs.
- **Free data feed.** Alpaca's free IEX feed carries a small slice of market volume, so volume-based signals are noisier than on the paid SIP feed. The bot scales its liquidity floor down automatically on IEX. A CSV fetched from IEX and backtested keeps the full-volume floor, which liquid large caps still clear.
- **Keys.** Shadow and paper modes expect Alpaca paper keys; live mode expects live keys.
- **Fills.** The simulator fills entries at the next bar's open with 2 bps of slippage, lets a stop win any bar that touches both stop and target, and fills gap-throughs at the open. Real fills will differ, more so in fast or thin names.
- **One account, one bot.** Give the bot an account of its own. Positions it did not open (a manual trade, leftovers from a crashed run) count toward its position limit, and **it closes them at flatten time along with its own**. Position sizes follow the broker after partial fills, but logged exit prices for flattened positions are estimates; the broker's statement is the record.
- **Late bars.** If one symbol's bar is published after the others for the same five minutes, that symbol's bar is skipped rather than replayed late.
- **Account rules.** Shorting needs a margin account. If your broker applies pattern-day-trader limits to your account, set `pdt_guard = true`; the bot then keeps its day-trade count in `workspace/risk_state.json` and stops at three in five sessions, counting positions still open.
- **Holidays.** The synthetic calendar treats every weekday as a session. Live runs use Alpaca's clock, including early closes.

## Layout

```
templates/            DESK_RULES.md + six seat templates (TOML front matter + markdown)
desk/
  templates.py        loads templates; renders Grok Bot setup messages and API prompts
  research.py         runs the six seats, validates and clamps their output, builds the brief
  brief.py            the brief: what the engine is allowed to trade today
  strategies.py       ORB and VWAP-pullback signal logic
  indicators.py       VWAP, EMA, ATR, opening range, relative volume
  risk.py             hard limits, sizing, halts, kill switch
  engine.py           the event loop shared by backtest, shadow, paper and live
  live.py             real-time session loop
  broker/             paper.py (simulator), alpaca.py (bracket orders)
  data/               synthetic.py, csvfeed.py, alpaca.py, yahoo.py
  llm/                mock.py, xai.py, anthropic_client.py
  journal.py          trade and decision logs, statistics, reports
  lab.py              replay on real sessions, forward-test ledger, nightly re-tune
  settle.py           second scoring of forward sessions once their bars have settled
  history.py          check of tracked daily signals on years of daily bars
  playbook.py         research strategies under test (not part of the default desk)
  experiments.py      experiment gates, experiment log, forward-test tracks
  cli.py              the commands above
lab/                  forward-test ledger, locked settings and the latest report (written by `desk lab`)
tests/                239 tests
```

Each run writes `trades.jsonl`, `decisions.jsonl` (every signal with the stage and reason it was accepted or turned down), `equity.jsonl` and `report.md` under `runs/`. The seats' outputs and the Desk Lead's accumulated lessons go under `workspace/`.
