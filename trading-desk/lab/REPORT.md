# Trading lab report

Generated 2026-12-29T16:39:39-05:00. Data: CSV data/yahoo_5m.csv, sessions 2026-10-05 to 2026-12-29. Simulated fills on real 5-minute bars; no orders were sent anywhere.

## Where things stand

- The default settings returned +5.37% over 30 sessions (t = +1.75). That is inside the range luck alone produces; it is not evidence of an edge or of the lack of one.
- Re-tuning every night returned +0.01% over 30 sessions (t = +0.01), 5.36 points worse than leaving the defaults alone on the same days.
- Recent winners did not reliably keep winning: the best third of settings by trailing score beat the worst third by -0.038% a day (t = -0.46), which is noise. Until that changes, re-tuning mostly chases the last few weeks.
- The best of 45 settings over the tuning window scores t = +1.97. With that many tries, a score near 2.8 is what the luckiest of them reaches with no edge at all, so only a score well above that means much.
- The forward test has 15 pre-committed sessions so far. It needs a few dozen before it can say anything.
- Scored again on settled bars, the 14 pre-committed sessions to 2026-12-28 returned +0.86% against +2.77% for the defaults; the rows written on the day said +2.62% against +1.91%. Trust the settled figures.

## The last 30 sessions

| Approach | Sessions | Return | Luck range (5-95%) | t | Trades | Win rate | Avg R | Max drawdown | Worst day |
|---|---|---|---|---|---|---|---|---|---|
| Defaults, never changed | 30 | +5.37% | +0.4% to +10.6% | +1.75 | 149 | 49% | +0.212 | 1.25% | -0.85% |
| Re-tuned nightly on the prior 20 sessions | 30 | +0.01% | -3.7% to +3.9% | +0.01 | 85 | 38% | -0.090 | 1.78% | -0.75% |
| Best in hindsight (both-both-2R-or30), not achievable | 30 | +6.81% | +1.3% to +12.8% | +2.03 | 149 | 49% | +0.214 | 1.28% | -0.85% |

The re-tuned row starts later than the others because it needs 20 sessions of history first. It changed settings 4 times and stood aside on 0 sessions. "Luck range" is where the total lands when the same days are reshuffled; a range that straddles zero means the sign is not established. t is how many standard errors the average day is from zero; below about 2 is indistinguishable from chance.

### Defaults by setup

| Group | Trades | Win rate | Avg R | P&L |
|---|---|---|---|---|
| orb | 12 | 33% | -0.183 | -497 |
| vwap_pullback | 137 | 50% | +0.247 | +5,854 |

### Defaults by side

| Group | Trades | Win rate | Avg R | P&L |
|---|---|---|---|---|
| long | 65 | 48% | +0.122 | +1,454 |
| short | 84 | 50% | +0.282 | +3,903 |

## Settings locked for the next session

**ORB + VWAP pullback, long and short, 1.5R target, 15-min opening range** (`both-both-1.5R-or15`), tuning-window score t = +1.97 over 2026-12-01 to 2026-12-29. Changed from `orb-both-1.5R-or30`.

Top and bottom of the tuning window:

| Settings | Score (t) | Return | Trades |
|---|---|---|---|
| ORB + VWAP pullback, long and short, 1.5R target, 15-min opening range (`both-both-1.5R-or15`) | +1.97 | +4.38% | 108 |
| ORB + VWAP pullback, long and short, 1.5R target, 30-min opening range (`both-both-1.5R-or30`) | +1.93 | +4.20% | 110 |
| VWAP pullback only, long and short, 1.5R target (`vwap-both-1.5R`) | +1.58 | +3.32% | 111 |
| ORB + VWAP pullback, long and short, 2R target, 15-min opening range (`both-both-2R-or15`) | +1.51 | +3.12% | 98 |
| ORB + VWAP pullback, long and short, 2R target, 30-min opening range (`both-both-2R-or30`) | +1.48 | +3.06% | 98 |
| ... | | | |
| ORB only, long only, 2R target, 15-min opening range (`orb-long-2R-or15`) | -0.43 | -0.31% | 14 |
| ORB only, long only, 3R target, 15-min opening range (`orb-long-3R-or15`) | -0.61 | -0.44% | 14 |
| ORB only, long only, 1.5R target, 15-min opening range (`orb-long-1.5R-or15`) | -0.69 | -0.49% | 14 |

## Forward test ledger

50 sessions recorded; 15 of them pre-committed (settings locked in this repository before the session happened). Pre-committed total: +2.44% vs +1.95% for the defaults.

| Session | Kind | Settings | Return | Trades | Wins | Defaults that day |
|---|---|---|---|---|---|---|
| 2026-12-08 | forward | `orb-both-3R-or30` | -0.49% | 2 | 0 | -0.88% |
| 2026-12-09 | forward | `orb-both-3R-or30` | +0.11% | 3 | 1 | +0.63% |
| 2026-12-10 | forward | `orb-both-3R-or30` | +1.40% | 3 | 3 | +1.51% |
| 2026-12-11 | forward | `orb-both-3R-or30` | -0.05% | 3 | 1 | +0.43% |
| 2026-12-14 | forward | `both-both-2R-or30` | +0.70% | 6 | 4 | +0.34% |
| 2026-12-15 | forward | `both-both-2R-or30` | +1.37% | 5 | 5 | +1.06% |
| 2026-12-16 | forward | `both-both-2R-or30` | -0.57% | 6 | 1 | -0.30% |
| 2026-12-17 | forward | `both-both-2R-or30` | +1.05% | 5 | 4 | +0.48% |
| 2026-12-18 | forward | `both-both-2R-or30` | +0.36% | 5 | 3 | +0.36% |
| 2026-12-21 | forward | `both-both-2R-or30` | -0.22% | 5 | 2 | -0.21% |
| 2026-12-22 | forward | `both-both-2R-or30` | -0.75% | 5 | 0 | -0.80% |
| 2026-12-23 | forward | `both-both-2R-or30` | -0.13% | 6 | 2 | -0.13% |
| 2026-12-24 | forward | `both-both-2R-or30` | -0.27% | 6 | 1 | -0.59% |
| 2026-12-28 | forward | `orb-both-1.5R-or30` | +0.11% | 3 | 1 | +0.03% |
| 2026-12-29 | forward | `orb-both-1.5R-or30` | -0.18% | 3 | 0 | +0.04% |

`forward` rows are the real test. `walkforward` rows were reconstructed after the fact under the same rule (settings chosen only from earlier sessions), so they are fair but not pre-registered.

### Settled re-score

The data source revises a session's bars after the close, and the rows above are written about forty minutes after the bell. Each pre-committed session is therefore scored a second time, with the same locked settings, once a later session exists in the data. The second score is kept in `lab/settled.jsonl`; the rows above are never changed.

| Pre-committed sessions | Re-tuned settings | Defaults | Trades |
|---|---|---|---|
| 14 (2026-12-08 to 2026-12-28), as recorded on the day | +2.62% | +1.91% | 63 |
| The same sessions on settled bars | +0.86% | +2.77% | 52 |

12 of the 14 sessions came out differently on settled bars (a different trade count, or a return at least 0.01 points away). The settled figures are the ones to trust. Not yet settled: 2026-12-29.

Between the last two downloads the bars of 2026-12-28 changed: of 780, 129 have a different volume (total volume 0.38 times what it was), 0 a different price, 0 were dropped and 0 added.

## Strategy research

45 ideas tested so far; 10 cleared the design gate and had the held-back sessions looked at; 8 were promoted to the forward test. With 45 tries, expect the luckiest no-edge idea to score about t = 2.8 on its design window, and expect roughly half of the no-edge ideas that reach the holdout to pass it by chance. The forward rows below are what count.

### Forward test of promoted strategies

| Track | Registered | Sessions | Return | t | Trades | Avg R forward | Settled: sessions, return, t, avg R | Avg R design | Avg R holdout |
|---|---|---|---|---|---|---|---|---|---|
| `late_momentum-E009` (retired) | 2026-12-07 | 15 | -0.53% | -0.66 | 42 | -0.073 | 14, -0.33%, -0.42, -0.056 | +0.089 | +0.055 |
| `late_momentum-E012` (retired) | 2026-12-07 | 15 | -1.39% | -2.32 | 42 | -0.084 | 14, -1.27%, -2.11, -0.083 | +0.067 | +0.106 |
| `late_momentum-E013` (retired) | 2026-12-07 | 15 | -1.98% | -2.97 | 42 | -0.158 | 14, -1.77%, -2.66, -0.148 | +0.102 | +0.123 |
| `rel_strength-E014` (retired) | 2026-12-07 | 15 | -1.25% | -2.31 | 42 | -0.077 | 14, -1.08%, -2.01, -0.067 | +0.062 | +0.018 |
| `daily_reversal-E021` | 2026-12-08 | 15 | +1.04% | +0.35 | 37 | +0.066 | 14, +1.03%, +0.35, +0.066 | +0.304 | +0.122 |
| `daily_reversal-E022` (retired) | 2026-12-08 | 15 | -1.37% | -0.60 | 40 | -0.016 | 14, -1.08%, -0.47, -0.002 | +0.186 | +0.108 |
| `pdh_fail-E026` | 2026-12-08 | 14 | -0.06% | -0.06 | 41 | +0.221 | 13, +0.01%, +0.02, +0.246 | +0.223 | +0.047 |
| `overnight_tug-E045` | 2026-12-23 | 3 | -0.20% | -0.68 | 9 | -0.074 | 2, +0.06%, +0.00, -0.007 | +0.146 | +0.035 |

Each track trades its own simulated account under the default hard limits, from the first session after it was registered. The first set of columns is what was written on the day, on bars the data source later revised; the settled columns score the same sessions again once a later session exists in the data (`lab/settled.jsonl`), and are the ones to trust.

### Long-history check of the tracked signals

Tracks that choose their trades at the open from daily information can have that choice replayed on years of daily bars: the same rule and parameters, in at the open and out at the close, slippage taken off both ends. Every session from 2026-10-05 onwards (the 5-minute data) is left out, so this shares nothing with the design window, the holdout or the forward test. It checks the direction of the signal, not the strategy: there is no stop or target. A signal is called supported only with a positive net average, a day-level t of 2 or more, and a positive average in most calendar years. Nothing is promoted or retired on this check.

| Track | Period | Days traded | Trades | Avg per trade, net | Before costs | Avg per day, net | t | Long leg | Short leg | Positive years | Supported |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `daily_reversal-E021` | 2016-12-30 to 2026-10-02 | 2128 | 5290 | +0.065% | +0.104% | +0.010% | +0.21 | +0.120% (t -0.16) | +0.017% (t -0.28) | 6 of 10 | no |
| `overnight_tug-E045` | 2016-12-30 to 2026-10-02 | 2441 | 13747 | +0.013% | +0.053% | +0.013% | +0.88 | +0.049% (t +1.44) | -0.025% (t -1.02) | 7 of 10 | no |

The per-day average takes each day's trades together first, and t is measured on those daily figures; the two averages differ when the days with many trades behave differently from the days with few. The legs show the per-trade average.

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
| E027 | inside_break | defaults | 20, +0.073, +0.23 | not looked at | rejected on design: avg +0.073R, t +0.23 (need > 0 and t >= 1.0) |
| E028 | midday_break | defaults | 205, -0.157, -1.83 | not looked at | rejected on design: avg -0.157R, t -1.83 (need > 0 and t >= 1.0) |
| E029 | abcd | defaults | 17, -0.430, -1.69 | not looked at | rejected on design: only 17 trades (need 20) |
| E030 | orb5_vwap | defaults | 127, +0.057, +0.40 | not looked at | rejected on design: avg +0.057R, t +0.40 (need > 0 and t >= 1.0) |
| E031 | parabolic_reversal | defaults; risk: min_reward_risk=1.0 | 14, +0.071, +0.29 | not looked at | rejected on design: only 14 trades (need 20) |
| E032 | lightning_bolt | defaults | 79, -0.053, -0.32 | not looked at | rejected on design: avg -0.053R, t -0.32 (need > 0 and t >= 1.0) |
| E033 | mountain_pass | defaults; risk: min_reward_risk=1.0 | 25, -0.098, -0.42 | not looked at | rejected on design: avg -0.098R, t -0.42 (need > 0 and t >= 1.0) |
| E034 | vwap_false_break | defaults | 39, -0.022, -0.08 | not looked at | rejected on design: avg -0.022R, t -0.08 (need > 0 and t >= 1.0) |
| E035 | vwap_reversal | defaults; risk: min_reward_risk=1.0 | 6, -0.150, -0.28 | not looked at | rejected on design: only 6 trades (need 20) |
| E036 | red_to_green | defaults | 30, +0.031, +0.15 | not looked at | rejected on design: avg +0.031R, t +0.15 (need > 0 and t >= 1.0) |
| E037 | late_periodicity | defaults | 189, -0.080, -2.42 | not looked at | rejected on design: avg -0.080R, t -2.42 (need > 0 and t >= 1.0) |
| E038 | market_reversal | defaults | 90, +0.267, +0.70 | not looked at | rejected on design: avg +0.267R, t +0.70 (need > 0 and t >= 1.0) |
| E039 | range_close | defaults | 141, +0.225, +1.59 | 90, -0.139 | failed holdout: avg -0.139R over 90 trades |
| E040 | volume_shock | defaults | 56, -0.097, -0.39 | not looked at | rejected on design: avg -0.097R, t -0.39 (need > 0 and t >= 1.0) |
| E041 | gap_go | defaults | 87, +0.130, +0.72 | not looked at | rejected on design: avg +0.130R, t +0.72 (need > 0 and t >= 1.0) |
| E042 | ema_cross | defaults | 216, -0.059, -0.63 | not looked at | rejected on design: avg -0.059R, t -0.63 (need > 0 and t >= 1.0) |
| E043 | noise_band | symbols=['SPY', 'QQQ'] | 50, +0.429, +1.21 | 23, -0.134 | failed holdout: avg -0.134R over 23 trades |
| E044 | orb_retest | defaults | 194, -0.224, -2.75 | not looked at | rejected on design: avg -0.224R, t -2.75 (need > 0 and t >= 1.0) |
| E045 | overnight_tug | defaults | 202, +0.146, +1.99 | 120, +0.035 | promoted to forward test as overnight_tug-E045 |
