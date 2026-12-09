# Trading lab report

Generated 2026-12-08T16:39:29-05:00. Data: CSV data/yahoo_5m.csv, sessions 2026-09-15 to 2026-12-08. Simulated fills on real 5-minute bars; no orders were sent anywhere.

## Where things stand

- The default settings returned +0.71% over 30 sessions (t = +0.25). That is inside the range luck alone produces; it is not evidence of an edge or of the lack of one.
- Re-tuning every night returned -0.92% over 30 sessions (t = -0.58), 1.63 points worse than leaving the defaults alone on the same days.
- Recent winners did not reliably keep winning: the best third of settings by trailing score beat the worst third by +0.049% a day (t = +0.51), which is noise. Until that changes, re-tuning mostly chases the last few weeks.
- The best of 45 settings over the tuning window scores t = +1.39. With that many tries, a score near 2.8 is what the luckiest of them reaches with no edge at all, so only a score well above that means much.
- The forward test has 1 pre-committed session so far. It needs a few dozen before it can say anything.

## The last 30 sessions

| Approach | Sessions | Return | Luck range (5-95%) | t | Trades | Win rate | Avg R | Max drawdown | Worst day |
|---|---|---|---|---|---|---|---|---|---|
| Defaults, never changed | 30 | +0.71% | -4.0% to +5.6% | +0.25 | 145 | 40% | -0.006 | 2.13% | -0.88% |
| Re-tuned nightly on the prior 20 sessions | 30 | -0.92% | -3.3% to +1.8% | -0.58 | 38 | 32% | -0.287 | 2.04% | -0.62% |
| Best in hindsight (orb-short-3R-or30), not achievable | 30 | +3.92% | -0.6% to +9.4% | +1.29 | 22 | 50% | +0.485 | 0.78% | -0.56% |

The re-tuned row starts later than the others because it needs 20 sessions of history first. It changed settings 3 times and stood aside on 0 sessions. "Luck range" is where the total lands when the same days are reshuffled; a range that straddles zero means the sign is not established. t is how many standard errors the average day is from zero; below about 2 is indistinguishable from chance.

### Defaults by setup

| Group | Trades | Win rate | Avg R | P&L |
|---|---|---|---|---|
| orb | 17 | 35% | -0.119 | -228 |
| vwap_pullback | 128 | 41% | +0.009 | +930 |

### Defaults by side

| Group | Trades | Win rate | Avg R | P&L |
|---|---|---|---|---|
| long | 70 | 37% | -0.072 | -900 |
| short | 75 | 43% | +0.056 | +1,602 |

## Settings locked for the next session

**ORB only, long and short, 3R target, 30-min opening range** (`orb-both-3R-or30`), tuning-window score t = +1.14 over 2026-11-10 to 2026-12-08. Unchanged.

Top and bottom of the tuning window:

| Settings | Score (t) | Return | Trades |
|---|---|---|---|
| ORB only, long only, 2R target, 30-min opening range (`orb-long-2R-or30`) | +1.39 | +0.87% | 8 |
| ORB only, long only, 3R target, 30-min opening range (`orb-long-3R-or30`) | +1.36 | +0.95% | 8 |
| ORB only, long only, 1.5R target, 30-min opening range (`orb-long-1.5R-or30`) | +1.32 | +0.66% | 5 |
| ORB only, long and short, 3R target, 30-min opening range (`orb-both-3R-or30`) | +1.14 | +3.23% | 27 |
| ORB only, long and short, 3R target, 15-min opening range (`orb-both-3R-or15`) | +0.95 | +2.23% | 33 |
| ... | | | |
| ORB + VWAP pullback, long only, 1.5R target, 15-min opening range (`both-long-1.5R-or15`) | -0.51 | -1.14% | 82 |
| ORB only, short only, 1.5R target, 30-min opening range (`orb-short-1.5R-or30`) | -0.54 | -0.48% | 13 |
| ORB + VWAP pullback, short only, 1.5R target, 30-min opening range (`both-short-1.5R-or30`) | -0.58 | -1.08% | 80 |

## Forward test ledger

36 sessions recorded; 1 of them pre-committed (settings locked in this repository before the session happened). Pre-committed total: -0.49% vs -0.88% for the defaults.

| Session | Kind | Settings | Return | Trades | Wins | Defaults that day |
|---|---|---|---|---|---|---|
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
| 2026-12-07 | walkforward | `orb-both-3R-or30` | +0.00% | 0 | 0 | -0.13% |
| 2026-12-08 | forward | `orb-both-3R-or30` | -0.49% | 2 | 0 | -0.88% |

`forward` rows are the real test. `walkforward` rows were reconstructed after the fact under the same rule (settings chosen only from earlier sessions), so they are fair but not pre-registered.

## Strategy research

26 ideas tested so far; 7 cleared the design gate and had the held-back sessions looked at; 7 were promoted to the forward test. With 26 tries, expect the luckiest no-edge idea to score about t = 2.6 on its design window, and expect roughly half of the no-edge ideas that reach the holdout to pass it by chance. The forward rows below are what count.

### Forward test of promoted strategies

| Track | Registered | Sessions | Return | t | Trades | Avg R forward | Avg R design | Avg R holdout |
|---|---|---|---|---|---|---|---|---|
| `late_momentum-E009` | 2026-12-07 | 1 | +0.07% | +0.00 | 3 | +0.009 | +0.089 | +0.055 |
| `late_momentum-E012` | 2026-12-07 | 1 | +0.07% | +0.00 | 3 | +0.009 | +0.067 | +0.106 |
| `late_momentum-E013` | 2026-12-07 | 1 | +0.07% | +0.00 | 3 | +0.009 | +0.102 | +0.123 |
| `rel_strength-E014` | 2026-12-07 | 1 | +0.15% | +0.00 | 3 | +0.169 | +0.062 | +0.018 |
| `daily_reversal-E021` | 2026-12-08 | 1 | -0.20% | +0.00 | 3 | -0.205 | +0.304 | +0.122 |
| `daily_reversal-E022` | 2026-12-08 | 1 | +0.06% | +0.00 | 3 | -0.007 | +0.186 | +0.108 |
| `pdh_fail-E026` | 2026-12-08 | 0 | +0.00% | +0.00 | 0 | n/a | +0.223 | +0.047 |

Each track trades its own simulated account under the default hard limits, from the first session after it was registered.

### Experiment log

| # | Strategy | Parameters | Design: trades, avg R, t | Holdout: trades, avg R | Verdict |
|---|---|---|---|---|---|
| E001 | late_momentum | defaults | 334, -0.244, -5.44 | not looked at | rejected on design: avg -0.244R, t -5.44 (need > 0 and t >= 1.0) |
| E002 | noise_band | defaults | 217, -0.073, -0.47 | not looked at | rejected on design: avg -0.073R, t -0.47 (need > 0 and t >= 1.0) |
| E003 | vwap_fade | defaults; risk: min_reward_risk=1.0 | 185, -0.246, -2.23 | not looked at | rejected on design: avg -0.246R, t -2.23 (need > 0 and t >= 1.0) |
| E004 | orb_fade | defaults; risk: min_reward_risk=1.0 | 183, -0.008, -0.08 | not looked at | rejected on design: avg -0.008R, t -0.08 (need > 0 and t >= 1.0) |
| E005 | gap_fade | defaults; risk: min_reward_risk=1.0 | 40, +0.187, +0.87 | not looked at | rejected on design: avg +0.187R, t +0.87 (need > 0 and t >= 1.0) |
| E006 | rel_strength | defaults | 67, -0.084, -0.54 | not looked at | rejected on design: avg -0.084R, t -0.54 (need > 0 and t >= 1.0) |
| E007 | pdh_break | defaults | 20, -0.016, -0.08 | not looked at | rejected on design: avg -0.016R, t -0.08 (need > 0 and t >= 1.0) |
| E008 | market_aligned | defaults | 432, -0.071, -0.71 | not looked at | rejected on design: avg -0.071R, t -0.71 (need > 0 and t >= 1.0) |
| E009 | late_momentum | reverse=True | 334, +0.089, +1.62 | 184, +0.055 | promoted to forward test as late_momentum-E009 |
| E010 | late_momentum | reverse=True, at=10:00, stop_datr=0.5 | 334, -0.113, -1.39 | not looked at | rejected on design: avg -0.113R, t -1.39 (need > 0 and t >= 1.0) |
| E011 | gap_fade | min_gap_pct=0.5; risk: min_reward_risk=1.0 | 45, +0.045, +0.22 | not looked at | rejected on design: avg +0.045R, t +0.22 (need > 0 and t >= 1.0) |
| E012 | late_momentum | reverse=True, basis=day | 333, +0.067, +1.24 | 182, +0.106 | promoted to forward test as late_momentum-E012 |
| E013 | late_momentum | reverse=True, basis=day, min_move_pct=0.5 | 268, +0.102, +1.69 | 158, +0.123 | promoted to forward test as late_momentum-E013 |
| E014 | rel_strength | at=15:30, n=3, market_filter=False, min_excess_pct=0.5, reverse=True, basis=prev_close, stop_datr=0.25, target_r=3.0 | 167, +0.062, +1.32 | 96, +0.018 | promoted to forward test as rel_strength-E014 |
| E015 | open_fade | defaults; risk: min_reward_risk=1.0 | 94, -0.096, -0.52 | not looked at | rejected on design: avg -0.096R, t -0.52 (need > 0 and t >= 1.0) |
| E016 | narrow_orb | defaults | 14, +0.048, +0.15 | not looked at | rejected on design: only 14 trades (need 20) |
| E017 | vwap_flip | defaults | 144, -0.000, -0.00 | not looked at | rejected on design: avg -0.000R, t -0.00 (need > 0 and t >= 1.0) |
| E018 | daily_reversal | defaults | 73, +0.109, +0.78 | not looked at | rejected on design: avg +0.109R, t +0.78 (need > 0 and t >= 1.0) |
| E019 | orb_in_play | defaults | 18, -0.528, -2.02 | not looked at | rejected on design: only 18 trades (need 20) |
| E020 | climax_fade | defaults; risk: min_reward_risk=1.0 | 30, -0.280, -0.54 | not looked at | rejected on design: avg -0.280R, t -0.54 (need > 0 and t >= 1.0) |
| E021 | daily_reversal | include_gap=True | 94, +0.304, +2.00 | 74, +0.122 | promoted to forward test as daily_reversal-E021 |
| E022 | daily_reversal | include_gap=True, lookback_days=5, min_move_pct=4.0 | 97, +0.186, +1.59 | 70, +0.108 | promoted to forward test as daily_reversal-E022 |
| E023 | overnight_carry | defaults | 214, +0.000, +0.00 | not looked at | rejected on design: avg +0.000R, t +0.00 (need > 0 and t >= 1.0) |
| E024 | pair_revert | defaults | 182, -0.015, -0.25 | not looked at | rejected on design: avg -0.015R, t -0.25 (need > 0 and t >= 1.0) |
| E025 | pdh_fail | defaults | 81, -0.441, -3.24 | not looked at | rejected on design: avg -0.441R, t -3.24 (need > 0 and t >= 1.0) |
| E026 | pdh_fail | reverse=True | 81, +0.223, +1.22 | 60, +0.047 | promoted to forward test as pdh_fail-E026 |
