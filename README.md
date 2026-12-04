# edge-or-noise

**An AI research agent for trading strategies that can't fool itself.**

Give it a trading idea in plain English. It turns the idea into exact rules, tests them, and tells you whether the result is an **edge** or just **noise**.

Lots of people are building AI agents that "find profitable strategies". Almost all of them overfit. An LLM that may keep tweaking until the backtest looks good will always find a winner. This project is built so the agent **can't do that**.

> Status: **v0.0, early build.** The data validator works; the runner and agent are next. See the [roadmap](#roadmap).

## The no-cheat rules

The whole project rests on five rules. Code, not prompts, enforces them:

1. **Rules are locked before any run.** Each hypothesis is written to a rule file, then hashed and timestamped *before* any data is loaded. A run against a changed rule counts as a new trial.
2. **Held-back data the agent never sees.** The agent only gets discovery data (e.g. 2019–2023). A separate runner owns the confirmation data (e.g. 2024–2026) and runs each locked rule there **once**.
3. **Every trial is counted.** Every variant tried is logged, and the significance bar rises with the number of trials.
4. **Baselines are built in.** Every result is compared automatically with random entries at the same times and with simply going long over the same window. If an idea doesn't beat those, it isn't an edge.
5. **The numbers come from the runner, not the LLM.** Reports are generated from the run logs. The agent may comment on them, but it never writes the statistics.

## How it works (planned)

```
idea (plain English)
   │
   ▼
agent ──► rule file (TOML) ──► lock (hash + timestamp) ──► trial log
                                     │
                                     ▼
                     runner: discovery data only ──► results
                                     │  passes the bar?
                                     ▼
                     runner: confirmation data, once ──► results
                                     │
                                     ▼
                           report (generated from the logs)
```

See [`docs/design.md`](docs/design.md) for the full design and [`examples/rules/`](examples/rules/) for the rule file format.

## Where this came from

It started as a night of manual research on NQ futures (1-minute bars, 2019–2026). Six ideas were tested by hand with this exact discipline:
- an opening-range breakout from a social media video
- a prop-firm ORB bot, with a 60-setting grid
- a gap fade
- intraday momentum into the close
- midday continuation, with and without stops

None passed. The one that came closest looked good on 2019–2023 and faded on 2024–2026. Doing that by hand was slow, and keeping it honest took real discipline. This project automates both.

## Data validator (works now)

Before any idea is tested, the data has to pass inspection. Bad data gives confident-looking garbage results.

```
python -m edge_or_noise.validate bars.parquet --tick 0.25
python -m edge_or_noise.validate bars.parquet --tick 0.25 --reference cash_index.parquet --other-feed broker.parquet
```

It checks:
- schema, missing values, duplicates, ordering and impossible OHLC bars
- prices off the tick grid
- regular-hours coverage and short sessions
- unexpected gaps outside the daily halt and weekends
- the largest moves, to check against the news

With a roll-free reference (e.g. the cash index), it also finds contract-roll jumps in an unadjusted continuous futures series. Those silently corrupt any idea that compares one day's close with the next day's open. Given a second feed of the same contract, it checks that the two agree.

On 7 years of real NQ 1-minute data, it found:
- 5 quarterly roll jumps of about 1% (in the stretches the reference covers; it lists its own holes)
- 8 unexpected data gaps
- 66 bad prints off the tick grid
- 94% agreement within 4 ticks with an independent broker feed, with no systematic offset

## Roadmap

- **v0.0: data validator.** ✅
- **v0.1: honest runner.** Locked rule files, a 1-minute bar simulator with costs, the discovery/confirmation split, baselines, a trial log and a generated markdown report. No AI yet.
- **v0.2: agent in the loop.** Plain-English idea → rule file → run → report. The demo: rerun the six ideas from the original research and reach the same verdicts.
- **v0.3: idea generation.** The agent proposes new ideas from what failed before, with a memory of past results.
- **v0.4: several markets.** Runs a result on other markets automatically to check it isn't specific to one.
- **Later:** a web dashboard of the scorecards, and export of rules that pass to NinjaScript strategy templates.

## Data

Market data is **not** included. Most futures data licences forbid redistribution. You'll need your own 1-minute OHLCV data (e.g. Databento, or your broker's data) in the format described in `docs/design.md`.

## Disclaimer

This is research software, not financial advice. Most strategy ideas have no edge. This tool exists to tell you that early, before you trade them.

## License

MIT
