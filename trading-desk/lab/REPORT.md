# Trading lab report

Generated 2026-12-07T14:05:53-05:00. Data: CSV data/yahoo_5m.csv, sessions 2026-09-14 to 2026-12-04. Simulated fills on real 5-minute bars; no orders were sent anywhere.

## Where things stand

- The default settings returned +1.54% over 30 sessions (t = +0.56). That is inside the range luck alone produces; it is not evidence of an edge or of the lack of one.
- Re-tuning every night returned -0.68% over 30 sessions (t = -0.44), 2.22 points worse than leaving the defaults alone on the same days.
- Recent winners did not reliably keep winning: the best third of settings by trailing score beat the worst third by +0.052% a day (t = +0.54), which is noise. Until that changes, re-tuning mostly chases the last few weeks.
- The best of 45 settings over the tuning window scores t = +1.41. With that many tries, a score near 2.8 is what the luckiest of them reaches with no edge at all, so only a score well above that means much.
- The forward test has 0 pre-committed sessions so far. It needs a few dozen before it can say anything.

## The last 30 sessions

| Approach | Sessions | Return | Luck range (5-95%) | t | Trades | Win rate | Avg R | Max drawdown | Worst day |
|---|---|---|---|---|---|---|---|---|---|
| Defaults, never changed | 30 | +1.54% | -2.8% to +6.4% | +0.56 | 141 | 42% | +0.022 | 2.13% | -0.85% |
| Re-tuned nightly on the prior 20 sessions | 30 | -0.68% | -3.1% to +1.9% | -0.44 | 45 | 33% | -0.225 | 1.82% | -0.61% |
| Best in hindsight (orb-short-3R-or30), not achievable | 30 | +4.36% | -0.0% to +9.9% | +1.46 | 21 | 52% | +0.583 | 0.65% | -0.56% |

The re-tuned row starts later than the others because it needs 20 sessions of history first. It changed settings 4 times and stood aside on 0 sessions. "Luck range" is where the total lands when the same days are reshuffled; a range that straddles zero means the sign is not established. t is how many standard errors the average day is from zero; below about 2 is indistinguishable from chance.

### Defaults by setup

| Group | Trades | Win rate | Avg R | P&L |
|---|---|---|---|---|
| orb | 16 | 38% | -0.109 | -97 |
| vwap_pullback | 125 | 42% | +0.039 | +1,635 |

### Defaults by side

| Group | Trades | Win rate | Avg R | P&L |
|---|---|---|---|---|
| long | 71 | 39% | -0.026 | -361 |
| short | 70 | 44% | +0.070 | +1,899 |

## Settings locked for the next session

**ORB only, long and short, 3R target, 30-min opening range** (`orb-both-3R-or30`), tuning-window score t = +1.32 over 2026-11-06 to 2026-12-04. Unchanged.

Top and bottom of the tuning window:

| Settings | Score (t) | Return | Trades |
|---|---|---|---|
| ORB + VWAP pullback, long and short, 2R target, 30-min opening range (`both-both-2R-or30`) | +1.41 | +4.03% | 95 |
| ORB only, long and short, 3R target, 30-min opening range (`orb-both-3R-or30`) | +1.32 | +3.66% | 27 |
| ORB + VWAP pullback, long and short, 1.5R target, 30-min opening range (`both-both-1.5R-or30`) | +1.31 | +2.27% | 109 |
| VWAP pullback only, long and short, 1.5R target (`vwap-both-1.5R`) | +1.21 | +2.23% | 107 |
| ORB + VWAP pullback, long and short, 3R target, 30-min opening range (`both-both-3R-or30`) | +1.20 | +3.51% | 89 |
| ... | | | |
| ORB + VWAP pullback, short only, 2R target, 15-min opening range (`both-short-2R-or15`) | -0.06 | -0.21% | 77 |
| ORB + VWAP pullback, short only, 1.5R target, 30-min opening range (`both-short-1.5R-or30`) | -0.15 | -0.31% | 79 |
| ORB only, short only, 1.5R target, 30-min opening range (`orb-short-1.5R-or30`) | -0.26 | -0.22% | 12 |

## Forward test ledger

34 sessions recorded; 0 of them pre-committed (settings locked in this repository before the session happened). 

| Session | Kind | Settings | Return | Trades | Wins | Defaults that day |
|---|---|---|---|---|---|---|
| 2026-11-13 | walkforward | `orb-short-2R-or15` | -0.14% | 1 | 0 | -0.03% |
| 2026-11-16 | walkforward | `orb-short-1.5R-or30` | -0.15% | 1 | 0 | -0.73% |
| 2026-11-17 | walkforward | `orb-short-1.5R-or30` | -0.27% | 2 | 0 | +0.82% |
| 2026-11-18 | walkforward | `orb-short-1.5R-or30` | +0.00% | 0 | 0 | -0.27% |
| 2026-11-19 | walkforward | `orb-short-1.5R-or30` | +0.41% | 3 | 2 | +1.45% |
| 2026-11-20 | walkforward | `orb-short-1.5R-or30` | +0.32% | 1 | 1 | +0.14% |
| 2026-11-23 | walkforward | `orb-short-1.5R-or30` | +0.00% | 0 | 0 | +0.52% |
| 2026-11-24 | walkforward | `orb-short-1.5R-or30` | -0.56% | 2 | 0 | -0.85% |
| 2026-11-25 | walkforward | `vwap-short-1.5R` | -0.61% | 3 | 0 | +0.64% |
| 2026-11-27 | walkforward | `vwap-short-1.5R` | -0.16% | 4 | 1 | +0.62% |
| 2026-11-30 | walkforward | `vwap-short-1.5R` | -0.50% | 4 | 0 | -0.19% |
| 2026-12-01 | walkforward | `orb-both-3R-or30` | +0.06% | 2 | 2 | +0.17% |
| 2026-12-02 | walkforward | `orb-both-3R-or30` | +0.11% | 1 | 1 | +0.42% |
| 2026-12-03 | walkforward | `orb-both-3R-or30` | -0.06% | 2 | 0 | -0.20% |
| 2026-12-04 | walkforward | `orb-both-3R-or30` | +0.17% | 2 | 1 | +0.22% |

`forward` rows are the real test. `walkforward` rows were reconstructed after the fact under the same rule (settings chosen only from earlier sessions), so they are fair but not pre-registered.
