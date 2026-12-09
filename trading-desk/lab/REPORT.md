# Trading lab report

Generated 2026-12-09T16:39:29-05:00. Data: Yahoo Finance 5-minute bars, sessions 2026-09-16 to 2026-12-09. Simulated fills on real 5-minute bars; no orders were sent anywhere.

## Where things stand

- The default settings returned +1.25% over 30 sessions (t = +0.45). That is inside the range luck alone produces; it is not evidence of an edge or of the lack of one.
- Re-tuning every night returned +0.12% over 30 sessions (t = +0.08), 1.13 points worse than leaving the defaults alone on the same days.
- Recent winners did not reliably keep winning: the best third of settings by trailing score beat the worst third by +0.037% a day (t = +0.40), which is noise. Until that changes, re-tuning mostly chases the last few weeks.
- The best of 45 settings over the tuning window scores t = +1.33. With that many tries, a score near 2.8 is what the luckiest of them reaches with no edge at all, so only a score well above that means much.
- The forward test has 2 pre-committed sessions so far. It needs a few dozen before it can say anything.

## The last 30 sessions

| Approach | Sessions | Return | Luck range (5-95%) | t | Trades | Win rate | Avg R | Max drawdown | Worst day |
|---|---|---|---|---|---|---|---|---|---|
| Defaults, never changed | 30 | +1.25% | -3.3% to +6.2% | +0.45 | 144 | 41% | +0.011 | 2.12% | -0.85% |
| Re-tuned nightly on the prior 20 sessions | 30 | +0.12% | -2.5% to +3.1% | +0.08 | 43 | 37% | -0.169 | 1.75% | -0.62% |
| Best in hindsight (orb-short-3R-or30), not achievable | 30 | +4.47% | +0.1% to +9.9% | +1.49 | 23 | 52% | +0.559 | 0.65% | -0.55% |

The re-tuned row starts later than the others because it needs 20 sessions of history first. It changed settings 2 times and stood aside on 0 sessions. "Luck range" is where the total lands when the same days are reshuffled; a range that straddles zero means the sign is not established. t is how many standard errors the average day is from zero; below about 2 is indistinguishable from chance.

### Defaults by setup

| Group | Trades | Win rate | Avg R | P&L |
|---|---|---|---|---|
| orb | 14 | 36% | -0.072 | +49 |
| vwap_pullback | 130 | 42% | +0.020 | +1,201 |

### Defaults by side

| Group | Trades | Win rate | Avg R | P&L |
|---|---|---|---|---|
| long | 67 | 34% | -0.157 | -1,704 |
| short | 77 | 47% | +0.157 | +2,953 |

## Settings locked for the next session

**ORB only, long and short, 3R target, 30-min opening range** (`orb-both-3R-or30`), tuning-window score t = +1.33 over 2026-11-11 to 2026-12-09. Unchanged.

Top and bottom of the tuning window:

| Settings | Score (t) | Return | Trades |
|---|---|---|---|
| ORB + VWAP pullback, long and short, 2R target, 30-min opening range (`both-both-2R-or30`) | +1.33 | +3.82% | 95 |
| ORB only, long and short, 3R target, 30-min opening range (`orb-both-3R-or30`) | +1.33 | +3.72% | 28 |
| ORB only, long and short, 2R target, 30-min opening range (`orb-both-2R-or30`) | +1.27 | +2.45% | 29 |
| ORB only, long and short, 3R target, 15-min opening range (`orb-both-3R-or15`) | +1.21 | +2.76% | 33 |
| VWAP pullback only, long and short, 2R target (`vwap-both-2R`) | +1.19 | +3.09% | 96 |
| ... | | | |
| ORB + VWAP pullback, long only, 2R target, 15-min opening range (`both-long-2R-or15`) | -0.21 | -0.50% | 81 |
| ORB + VWAP pullback, short only, 1.5R target, 30-min opening range (`both-short-1.5R-or30`) | -0.29 | -0.60% | 82 |
| ORB + VWAP pullback, long only, 1.5R target, 15-min opening range (`both-long-1.5R-or15`) | -0.34 | -0.72% | 80 |

## Forward test ledger

37 sessions recorded; 2 of them pre-committed (settings locked in this repository before the session happened). Pre-committed total: -0.39% vs -0.26% for the defaults.

| Session | Kind | Settings | Return | Trades | Wins | Defaults that day |
|---|---|---|---|---|---|---|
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
| 2026-12-09 | forward | `orb-both-3R-or30` | +0.11% | 3 | 1 | +0.63% |

`forward` rows are the real test. `walkforward` rows were reconstructed after the fact under the same rule (settings chosen only from earlier sessions), so they are fair but not pre-registered.

## Strategy research

26 ideas tested so far; 7 cleared the design gate and had the held-back sessions looked at; 7 were promoted to the forward test. With 26 tries, expect the luckiest no-edge idea to score about t = 2.6 on its design window, and expect roughly half of the no-edge ideas that reach the holdout to pass it by chance. The forward rows below are what count.

### Forward test of promoted strategies

| Track | Registered | Sessions | Return | t | Trades | Avg R forward | Avg R design | Avg R holdout |
|---|---|---|---|---|---|---|---|---|
| `late_momentum-E009` | 2026-12-07 | 2 | -0.47% | +0.00 | 6 | -0.101 | +0.089 | +0.055 |
| `late_momentum-E012` | 2026-12-07 | 2 | -0.04% | +0.00 | 6 | +0.230 | +0.067 | +0.106 |
| `late_momentum-E013` | 2026-12-07 | 2 | -0.05% | +0.00 | 6 | +0.230 | +0.102 | +0.123 |
| `rel_strength-E014` | 2026-12-07 | 2 | -0.01% | +0.00 | 6 | +0.186 | +0.062 | +0.018 |
| `daily_reversal-E021` | 2026-12-08 | 2 | -0.61% | +0.00 | 5 | -0.290 | +0.304 | +0.122 |
| `daily_reversal-E022` | 2026-12-08 | 2 | +0.31% | +0.00 | 6 | +0.080 | +0.186 | +0.108 |
| `pdh_fail-E026` | 2026-12-08 | 1 | -0.06% | +0.00 | 6 | +0.462 | +0.223 | +0.047 |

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
