# Design

## Components

| Module | Job | Can it see confirmation data? |
|---|---|---|
| `validate.py` | Check bars before use: integrity, tick grid, coverage, gaps, roll jumps (against a reference), agreement with a second feed | n/a: it runs before the split |
| `config.py` | Project settings: data path, market, costs, **the split**, significance level. Lives in `edge.toml`, never in a rule | n/a |
| `rules.py` | Parse a rule file, fill in defaults, validate it, hash it | No |
| `trials.py` | Hash-chained, append-only log of every lock and every run. Sets the significance bar | No |
| `data.py` | Load bars and serve sessions: history up to a date, with trades counted only inside a window | It serves the confirmation window only to `runner.confirm()` |
| `engine.py` | Simulate a rule on sessions: entries, stops, targets, time exits, costs | Whatever it is handed |
| `baselines.py` | Always-long at the same times and distances, and the same trades on random other days | Same as the engine |
| `runner.py` | `discover()` and `confirm()`: the only entry points that touch data | Only through `confirm()`, gated (below) |
| `report.py` | Write the markdown report from the trial log | Reads logged summaries only |
| `agent.py` | LLM layer (v0.2): idea → rule file, and commentary on one discovery run. The model runs locally (Ollama), through the Anthropic API, or in a chat by hand | **Never**, and never sees confirmation results. No tools: two single requests whose inputs are fixed by code |

## The no-cheat contract, as code

1. **The split is not the rule's business, and the config is pinned.** Discovery and confirmation dates live in the project config (`edge.toml`), so a rule file can't move them. The first log entry (`init`) stores a hash of every setting that decides a result: the split and the market and stats settings. Every lock and run refuses if `edge.toml` no longer matches, so you can't move the split, lower the bar or zero the costs after the fact. Changing settings means starting a new log.
2. **Lock before data.** `discover()` refuses a rule whose hash has no `lock` entry in the trial log.
3. **What gets hashed:** the *normalized* rule (all defaults filled in, sorted JSON), not the raw TOML. Changing any field, or a default in code, gives a new hash and therefore a new trial.
4. **One primary metric, chosen by the engine:** **R** (profit / stop distance) if the rule has a stop, otherwise **basis points** of the entry price. Both are net of costs. The rule author can't pick the one that looks better.
5. **Pass rule, as code:** discovery passes when
   - `t ≥ bar(n_trials + prior_trials)`, and
   - the mean beats **both** baselines by at least `baseline_margin` (in the primary metric).
6. **The bar** is the two-sided Bonferroni critical value at level `alpha` for the *current* total number of locked trials: `z(1 − alpha / (2·n))`. That's 1.96 for 1 trial and 2.39 for 3. It is recomputed every time a report is generated, so early trials don't keep an easier test.

   **Trials from before the log.** `n` also counts `stats.prior_trials` from `edge.toml`: ideas already tried on the same data before this log started, in notebooks, scripts or by eye. The setting is part of the pinned config, so it must be set before the first run and can't be lowered afterwards. It fixes the multiple-testing count only. If the *confirmation* window itself was looked at before the log started, no setting makes it held-back again: the clean fix is a confirmation window of data nobody has seen.
7. **Confirmation is gated and runs once.** `confirm()` refuses unless the rule's latest discovery run passes **under the current bar**, that run used the **current engine version and the same data file**, and the hash has never been confirmed. The log counts how many confirmation runs the held-back data has served, and every report shows that count. The agent never receives confirmation results.
8. **The numbers come from the log.** Run entries store the summary statistics. `report.py` reads only those.
9. **Tamper evidence.** Each log entry stores the hash of the previous entry. `trials.verify()` detects edits, reordering and deletions anywhere except the **end** of the log. Truncating the tail leaves a valid chain, and nothing inside the log can detect that. To catch it, record the entry count and latest hash shown in every report somewhere outside the log, e.g. a commit message or a public post.
10. **Provenance.** Each run entry records the engine version (git commit) and a fingerprint of the data file (path, size, modification time).

### If an engine bug is found after a confirmation run (planned, not built yet)

The run stays in the log: it is never deleted or edited. The fix ships as a new engine version. A rule may be confirmed again under the new version only with a `reconfirmation` entry that names the bug. The report then shows both runs and flags the rule as *reconfirmed*. That rerun still counts as a use of the held-back data. In v0.1, `confirm()` simply refuses a second run.

## Data handoff across the split

- **Discovery** loads only bars up to the end of the discovery window. It cannot see a single bar after it, not even the next morning's open.
- **Confirmation** loads bars up to the end of the confirmation window, including everything before it as warm-up history for lookbacks (e.g. a 20-day range), but counts trades only inside the confirmation window.
- The data validator runs on the loaded bars first. Errors refuse the run. Contract-roll warnings matter for close-to-open signals.

## Bar data format

Parquet or CSV with columns `ts, open, high, low, close, volume`. `ts` is a UTC timestamp, one row per 1-minute bar, and the bar is labelled at its **start**. Minutes with no trades may be missing. The loader converts to exchange time with `tz_convert` (never a fixed offset, so daylight saving time is handled).

## Simulation conventions

- **Sessions:** only sessions with at least `min_rth_bars` regular-hours bars are traded. Half-days and sessions with missing data are skipped. Lookbacks such as the daily-range average use **all** sessions, shifted by one day, so they never include the trade day.
- **Prices at a time:** the open of the 1-minute bar that *starts* at that time. If that bar is missing, the day is skipped.
- **Entry** fills at the open of the entry-minute bar. That price is known at that moment, so there is no lookahead.
- **Breakout entry** (`opening_range_breakout`): the range is the high and low of the bars starting in `[range_start, range_end)`; every one of them must exist. A break is the first bar starting in `[range_end, entry_until)` that closes strictly beyond the range. The trade enters at the open of the next bar, which must start the very next minute, or the day is skipped. With `both`, the first break either way decides the day; `long` or `short` watches only that side, as a resting stop order would. One trade a day at most. A day whose entry opens beyond the range's opposite edge is skipped, since the stop would sit on the wrong side.
- **Stops and targets** are checked from the entry bar onward, the entry bar included, because its high and low happen after its open. If one bar hits both, the stop counts. Fills are at the stop or target price, with no extra slippage beyond the cost.
- **Time exit:** the close of the last regular-hours bar at or before the exit time.
- **Cost:** a fixed number of points per round trip, from the config.
- **Zero signal:** days where the signal has no direction (e.g. the price is exactly unchanged) are skipped.
- **Prior close:** the close of the last regular-hours bar of the previous session that has any regular-hours bars, half-days included. It's the real prior close even when that session isn't traded.
- **Contract rolls:** an unadjusted continuous futures series jumps when it switches contract, and the jump lands between one session's close and the next session's open. Signals that compare prices across sessions (`direction_vs_prior_close`) refuse to run until `market.roll_calendar` is set:
  - `"expiry_week"` skips Monday to Friday of the week of the third Friday of March, June, September and December. Checked on NQ against a roll-free cash-index reference: all 8 contract switches it could see (Dec 2022 to Sep 2026) fell on that week's Monday, Tuesday or Wednesday. The skipped days are recorded in the run and shown in the report.
  - `"none"` skips nothing, for back-adjusted data or a deliberate choice.

## Signal types

| type | fields | direction |
|---|---|---|
| `direction_since` | `anchor_time`, `entry_time` | sign(price at entry_time − price at anchor_time). The anchor is the anchor_time price |
| `direction_vs_prior_close` | `signal_time`, `entry_time`, `fade`, `min_move_pct` | sign(price at signal_time − prior close), reversed when `fade = true`. No trade if the move is under `min_move_pct` % of the prior close. Entry at `entry_time` (at or after `signal_time`). The anchor is the prior close |
| `opening_range_breakout` | `range_start`, `range_end`, `entry_until` | Long on the first 1-minute close above the range high, short below the low, before `entry_until`; entry at the next bar's open (see *Breakout entry*). The anchor is the range's opposite edge |

`direction` filter: `both`, `long` or `short`, applied to the trade side after any fade. For a breakout it decides which side of the range is watched.
Stops: `none`, `{type="points", points}`, `{type="range_fraction", fraction, lookback_days}` (fraction of the average regular-hours high-low range over the previous sessions), `{type="anchor"}` (distance |entry − anchor|, on the losing side of the entry; for a gap fade that's the gap's size beyond the entry, and a 1R target is the prior close; for a breakout, the stop sits at the range's opposite edge).
Targets: `none` or `{type="r_multiple", r}` (needs a stop).
