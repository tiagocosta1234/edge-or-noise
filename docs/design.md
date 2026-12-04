# Design

## Components

| Module | Job | Can it see confirmation data? |
|---|---|---|
| `validate.py` | Check bars before use: integrity, tick grid, coverage, gaps, roll jumps (against a reference), agreement with a second feed | n/a: it runs before the split |
| `data.py` | Load 1-minute OHLCV bars, convert to exchange time and split them into discovery and confirmation sets | It owns both sets and hands out only what it's asked for |
| `rules.py` | Parse a rule file, validate it, and lock it (hash + timestamp) | No |
| `runner.py` | Simulate a locked rule on bars: entries, stops, targets, time exits, costs | Only through `confirm()`, once per lock hash |
| `baselines.py` | Random-entry and always-long baselines at the same times and distances | Same rule as the runner |
| `trials.py` | Append-only log of every lock and every run. Sets the significance bar for the number of trials | No |
| `report.py` | Write the markdown report from the trial log | No |
| `agent/` | LLM layer: idea → rule file, and commentary on reports | **Never** |

## The no-cheat contract, as code

1. `runner.discover(rule)` refuses a rule that isn't locked.
2. `runner.confirm(rule)` refuses a lock hash that already has a confirmation run in the trial log. Each lock gets one confirmation run, ever.
3. Changing any field of a rule changes its hash, so the edit counts as a new trial.
4. The significance bar is computed from the trial count, starting with a Bonferroni-style correction. Better methods (e.g. deflated Sharpe) can come later.
5. `report.py` reads numbers only from the trial log. The agent's commentary goes in its own section, labelled as commentary.

## Bar data format

Parquet or CSV with columns `ts, open, high, low, close, volume`. `ts` is a UTC timestamp, one row per 1-minute bar, and the bar is labelled at its **start**. Minutes with no trades may be missing. The loader converts to exchange time with `tz_convert` (never a fixed offset, so daylight saving time is handled).

## Simulation rules (v0.1)

- Signals use only bars that have closed. An entry fills at the next bar's open.
- Stops and targets are checked on 1-minute bars, starting with the bar after entry. If one bar hits both, the stop counts.
- Cost is a fixed number of points per round trip (configurable per market).
- Every trade has a time exit (e.g. 15:59), so nothing is held overnight unless the rule says so.
