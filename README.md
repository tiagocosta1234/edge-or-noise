# edge-or-noise

[![CI](https://github.com/tiagocosta1234/edge-or-noise/actions/workflows/ci.yml/badge.svg)](https://github.com/tiagocosta1234/edge-or-noise/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/tiagocosta1234/edge-or-noise)](https://github.com/tiagocosta1234/edge-or-noise/releases)
![Python 3.11 to 3.14](https://img.shields.io/badge/python-3.11%20to%203.14-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
![mypy: strict](https://img.shields.io/badge/mypy-strict-blue)

**An AI research agent for trading strategies that can't fool itself.**

Give it a trading idea in plain English. It turns the idea into exact rules, tests them, and tells you whether the result is an **edge** or just **noise**.

Lots of people are building AI agents that "find profitable strategies". Almost all of them overfit. An LLM that may keep tweaking until the backtest looks good will always find a winner. This project is built so the agent **can't do that**.

> Status: **v1.0.** The data validator, the honest runner, the agent loop and `propose` (the model suggests ideas, under seven honesty rules) work, and the [six-idea demo](demo/RESULTS.md) has been run. The agent can only express ideas the rule language covers: three signal types so far (direction since a time, direction versus the prior close, and an opening-range breakout), with no indicators. See the [roadmap](#roadmap).

## What a run looks like

Real output from the [six-idea demo](demo/RESULTS.md), shortened. The model ran on this machine (`qwen3:30b-a3b` under Ollama). First, an idea the rule language can express:

```
$ python -m edge_or_noise idea "At 12:00, trade in the direction of the move since the 09:30 open; exit at 15:59." --local
Rule written to demo/rules/direction-since-0930-1200-da0a83a7.toml:
  [signal] type = "direction_since", anchor_time = "09:30", entry_time = "12:00"
  [exit]   time = "15:59", no stop, no target

Locking adds a trial for good: 2151 now, 2152 after.

discover: n=1041 mean +5.5867 bp t +2.12
Verdict (decided by code): FAIL: t 2.12 is below the bar 4.23
```

A t of 2.12 would pass a naive test at 5%. Here it fails, because thousands of variants had already been tried on this data, and the bar counts every one of them.

An idea it can't express is refused, and nothing is locked:

```
$ python -m edge_or_noise idea "Trade a breakout of the first 15 minutes' range: long above the high, short below the low, only when ADX shows a trend and price is on the same side of the 50 EMA." --local
The rule language can't express this idea exactly, so nothing was locked:
  - Requires ADX indicator to confirm trend (not supported by rule language)
  - Requires 50 EMA indicator to determine price side (not supported by rule language)
  - Requires breakout of the first 15 minutes' range (not supported by rule language; ...)
```

Full transcripts of all six ideas are in [`demo/runs/`](demo/runs), including the one the model got wrong.

## The no-cheat rules

The whole project rests on five rules. Code, not prompts, enforces them:

1. **Rules are locked before any run.** Each hypothesis is written to a rule file, then hashed and timestamped *before* any data is loaded. A run against a changed rule counts as a new trial.
2. **Held-back data the agent never sees.** The agent only gets discovery data (e.g. 2019–2023). A separate runner owns the confirmation data (e.g. 2024–2026). It runs a locked rule there **once**, and only if that rule passed discovery under the current bar.
3. **Every trial is counted.** Every variant tried is logged, and the significance bar rises with the number of trials.
4. **Baselines are built in.** Every result is compared automatically with random entries at the same times and with simply going long over the same window. If an idea doesn't beat those, it isn't an edge.
5. **The numbers come from the runner, not the LLM.** Reports are generated from the run logs. The agent may comment on them, but it never writes the statistics.

## How it works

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

## Quick start (the runner, no AI)

```
pip install -e ".[dev]"
cp edge.example.toml edge.toml        # point [data].path at your 1-minute bars; set the split
python -m edge_or_noise lock     examples/rules/midday_continuation.toml
python -m edge_or_noise discover examples/rules/midday_continuation.toml
python -m edge_or_noise confirm  examples/rules/midday_continuation.toml   # refused unless discovery passed
python -m edge_or_noise report
python -m edge_or_noise verify   # checks the trial log's hash chain
```

What the runner enforces:
- **Locked rules only.** `discover` refuses a rule that isn't locked. The lock hashes the normalized rule, so any change is a new trial.
- **Discovery can't peek.** It loads bars only up to the end of the discovery window. The split lives in `edge.toml`, not in the rule. The log is pinned to a hash of the split, market and stats settings, so editing them after the fact is refused.
- **The metric is chosen for you.** It's R when the rule has a stop and basis points when it doesn't, so the author can't pick the one that looks better.
- **The pass bar is code.** To pass, t must clear the two-sided Bonferroni bar for *all* trials so far, and the mean must beat both baselines: always long, and the same trades on random days.
- **Earlier peeking counts too.** Ideas you tried on the same data before starting the log go in `stats.prior_trials`, which raises the bar. It's pinned with the rest of the config, so it can't be lowered later.
- **Confirmation is gated and runs once.** It needs a discovery pass under the current bar, from the current engine version on the same data. A rule that passed when it was locked can fail later, as more trials raise the bar. Each rule gets one run, ever, and the report shows how many times the held-back data has been used.
- **The log is tamper-evident.** It's append-only and hash-chained, so edits, reordering and deletions are detected, except entries removed from the end. For that, record the entry count and latest hash shown in every report somewhere else. Every run also records the engine version and a fingerprint of the data file.

**Proof it's correct:** run on 7 years of real NQ data, the engine reproduces the original hand-run studies:
- **Midday continuation (H3), trade for trade:** 1,676 trades with identical days and sides; discovery +0.0575R at t 1.35. The runner then **refused** confirmation, because 1.35 is below the bar.
- **Gap fade (H1) and afternoon momentum (H2):** the same verdicts, with every differing day explained. The hand-run script took the previous *traded* day's close, so after a half-day it used a close from two days earlier; the engine uses the real prior close. The test checks that no difference has any other cause.
- **Contract rolls are handled, not ignored.** Signals that use the prior close refuse to run until `edge.toml` says how to find roll days, and every run records the days it skipped.

## The agent

The model can run in three places. The checks are the same for all three, and the lock entry records which one wrote the rule.

| | Command | Cost | Recorded as |
|---|---|---|---|
| **On your machine** | `idea "..." --local` | free | `source: local`, model name and weights digest |
| Claude through the API | `idea "..."` | API credits | `source: api`, model and request IDs |
| Any chat, by hand | `idea "..." --manual`, then `--reply` | free | `source: manual` |

### On your machine (recommended)

Install [Ollama](https://ollama.com), get a model, and run:

```
ollama pull qwen3:30b-a3b
python -m edge_or_noise idea "At noon, trade in the direction of the move since the open; exit at 15:59." --local
```

`--local` uses `qwen3:30b-a3b` by default; `--local gemma4` or any other Ollama model works too. Nothing leaves your machine. The reply is held to the same JSON schema as the API's, at temperature 0 with a fixed seed, and the model's digest goes into the lock entry, so the exact weights that wrote a rule are on record. On a CPU (tested on a Ryzen 7 5700X with 32 GB of memory) a translation takes about 4 minutes. `OLLAMA_HOST` points it at another machine.

### Claude through the API

```
pip install -e ".[agent]"
ant auth login                  # or set ANTHROPIC_API_KEY
python -m edge_or_noise idea "At noon, trade in the direction of the move since the open; exit at 15:59."
```

### What happens, whichever model runs

1. **Translate, with no data.** The model (by default Claude, `claude-opus-5-5`) turns the idea into a rule file. The request holds the idea and the rule format, and nothing else: no prices, no results. The output is checked against the rule schema; an invalid rule is sent back with the error, at most 3 times.
2. **Say what changed.** Every place the rule differs from the idea, or fills in something the idea left open, is listed. If the rule language can't express the idea exactly, the command stops there and **nothing is locked**. It never quietly approximates.
3. **You approve.** It shows the rule and how many trials locking it will make, then asks. `--yes` skips the question.
4. **Lock and discover.** The lock entry records the idea text, the listed differences, and which model wrote the rule.
5. **Verdict by code, commentary by the model.** The pass/fail line comes from the runner. The model then comments on the discovery run only, quoting numbers and comparisons that code worked out, with their units; it never receives confirmation results.

There is no path from the agent to `confirm`. Confirmation stays a command you run yourself.

### Any chat, by hand

`--manual` writes the same translation request to a prompt file you paste into any chat with Claude; `--reply` runs the JSON it gives back:

```
python -m edge_or_noise idea "At noon, trade in the direction of the move since the open; exit at 15:59." --manual
python -m edge_or_noise idea "At noon, trade in the direction of the move since the open; exit at 15:59." --reply reply.json
```

The reply goes through the same checks as an API reply: schema, rule validation, and the refusal of anything the rule language can't express. An invalid reply stops with an error you can paste back into the chat. The lock entry records `source: manual`, so the log shows the translation didn't come from the API. For commentary, `--reply` writes a second prompt file holding only what the API request would hold; the verdict comes from the code either way.

### Measuring translation

`python -m edge_or_noise.evaluate` scores a local model's translations against [16 ideas with known answers](evals/translation/cases.toml): ten with the correct rule and six the language can't express. Each case comes out as `correct`, `wrong_rule`, `false_refusal`, `false_acceptance` (an inexpressible idea turned into a rule, the worst outcome) or `error`. Translation sees no data, and the eval never locks a rule or writes to a trial log, so running it spends no trials.

The cases were split before any run. The `dev` cases may be looked at while changing the prompt. The `heldout` cases, which include the six demo texts word for word, are scored once per prompt version. Every run records the model, its digest and a hash of the prompt and the cases. Results go to `evals/translation/scored/`, one line per case as it finishes, and each prompt version is summarised in [`evals/translation/RESULTS.md`](evals/translation/RESULTS.md). The translator's current prompt (v1) gets 15 of 16 correct on the first set, 9 of 10 on a second and 7 of 8 on a third, with no false acceptances. A v2 aimed at the gap-fade miss fixed it but broke a breakout case, so it failed the rule set before the run and wasn't merged. A v3 failed too (one false acceptance and three regressions on a third case set), so the translator still uses v1. `--resume FILE` finishes an interrupted run, as long as the model, prompt and cases are unchanged.

### Letting the model suggest ideas (`propose`)

```
python -m edge_or_noise propose --n 3 --local
```

An agent that reads past results and suggests the next variant is the textbook way to overfit, so `propose` runs under rules written down [before any code](docs/v0.3-propose.md), each one enforced in code and tested:

1. **Every locked proposal is a trial.** It raises the Bonferroni bar for every rule, like any other lock. A proposal that is never locked never touched data and doesn't count.
2. **The bar is shown before every lock**, also with `--yes`: "bar now t X, after this lock t Y". The session ends with how many trials it added and how far the bar moved.
3. **The model never sees confirmation results.** It gets each locked rule with its discovery numbers (n, mean, t, win %) and its verdict under the current bar. No prices, no confirmation, no data fingerprints. A test checks what is actually sent.
4. **No silent parameter tweaks.** An exact duplicate of a locked rule is skipped. A near-duplicate, where only numbers or times differ, isn't locked unless you pass `--allow-near`, and then it's a trial and the lock says which rule it copies.
5. **At most 5 ideas a session** (`--n`, default 3). More ideas only means more trials for the same evidence.
6. **Provenance on every lock.** The lock keeps the translator's record and adds the propose session, the model, the prompt's hash and the model's reason. The report says which trials a model suggested.
7. **The translator gets the idea text only**, never the model's reason or past results, because that's the input the translation eval measured.

Each idea then goes the `idea` way: translate, check, approve, lock, discover. A rule the config can't run (a prior-close signal with no roll calendar) is never locked. `propose` never runs confirmation, and there is no automatic loop: one session is one command a person starts.

What it doesn't do yet: nobody has measured whether the model's ideas are any good. That needs its own pre-registered check, planned after v1.0.

## Where this came from

It started as a night of manual research on NQ futures (1-minute bars, 2019–2026). Six ideas were tested by hand with this exact discipline:
- an opening-range breakout from a social media video
- an ORB bot, with a 60-setting grid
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

## Development

```
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest --cov
```

CI runs the same checks on Python 3.11 to 3.14, plus Windows. The tests use synthetic bars, so they
need no market data. Warnings fail the test suite. See [CONTRIBUTING.md](CONTRIBUTING.md) and the
[changelog](CHANGELOG.md).

## Roadmap

- **v0.0: data validator.** ✅
- **v0.1: honest runner.** ✅ Locked rule files, a 1-minute bar simulator with costs, the discovery/confirmation split, baselines, a trial log and a generated markdown report. No AI yet.
- **v0.2: agent in the loop.** ✅ Plain-English idea → rule file → run → report. The loop is built (above), with a no-API manual mode, and prior-close signals reproduce the hand-run gap and momentum results. The [six-idea demo](demo/RESULTS.md) has run once: five of six outcomes matched the pre-registration, both inexpressible ideas were refused, and the local model wrongly refused the gap fade. Known gap: translation with one 30B local model isn't fully reliable yet.
- **v0.3 / v1.0: idea generation.** ✅ `propose`: the model suggests ideas from the trial log under seven honesty rules ([above](#letting-the-model-suggest-ideas-propose)). The trial log is its only memory.
- **v0.4: several markets.** Runs a result on other markets automatically to check it isn't specific to one.
- **Later:** a web dashboard of the scorecards, and export of rules that pass to NinjaScript strategy templates.

## Data

Market data is **not** included. Most futures data licences forbid redistribution. You'll need your own 1-minute OHLCV data (e.g. Databento, or your broker's data) in the format described in `docs/design.md`.

## Disclaimer

This is research software, not financial advice. Most strategy ideas have no edge. This tool exists to tell you that early, before you trade them.

Built with AI assistance.

## License

MIT
