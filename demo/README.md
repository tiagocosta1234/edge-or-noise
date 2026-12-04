# Six-idea demo: pre-registration

Written and committed on 4 Dec 2026, **before any of these runs**. The git history shows this file
came first.

The demo reruns the six ideas from the original night of hand research on NQ futures, this time
through the agent. A model translates each idea into a rule without seeing any data, the engine locks
and runs it, and code decides the verdict. The aim is to reach the same verdicts the hand-run
reached, with every step on record.

This is a **reproduction, not a fresh test**. These ideas were already tried on this data by hand, so
nothing here can count as new evidence for an edge. That's also why the demo has its own trial log,
`demo-trials.jsonl`. Counting them again in a research log would count them twice.

## How it runs

1. `python -m edge_or_noise idea "<text>" --manual --config demo/edge.toml --rules-dir demo/rules`
   writes a prompt file for each idea.
2. Each prompt goes into a **fresh claude.ai chat, one chat per idea, with memory off**. That chat has
   never seen this data or these results. The development session that built the tool has, so it
   doesn't write the translations.
3. Each reply is saved as JSON and run with `--reply`. The lock entry records `source: manual`.
4. Only discovery runs (2019-10 to 2023-12). Confirmation is never run in this demo.

Settings are in [`edge.example.toml`](edge.example.toml). `prior_trials = 2150` counts the variants
tried on this data before the tool existed, so the bar is about t ≥ 4.23.

## The ideas and what we expect

The idea texts below are exactly what the chats get. Texts 1 and 2 are written from notes on the
original ideas, not copied from them.

| # | Idea | Expected |
|---|---|---|
| 1 | Mark the high and low of the first 30 minutes after the 09:30 open. If a 10-minute candle closes below the opening-range low, wait for a pullback to the 20 EMA on the 2-minute chart and go short. Stop above the opening range, exit by the close. | **Refused**: the rule language has no opening range, candle-close condition or EMA. Nothing locked. |
| 2 | Trade a breakout of the first 15 minutes' range: long above the high, short below the low, only when ADX shows a trend and price is on the same side of the 50 EMA. | **Refused**: no breakout entries, ADX or EMA. Nothing locked. |
| 3 | When NQ opens at least 0.3% away from yesterday's close, fade the gap at the 09:30 open. Target yesterday's close, stop the same distance on the other side, otherwise exit at 15:59. | **FAIL**. Hand-run discovery: t −0.07, in R. |
| 4 | If the 10:00 price is above yesterday's close, buy at 15:30; if below, sell. Exit at 15:59. | **FAIL**. Hand-run discovery: t −1.39, in bp. |
| 5 | At 12:00, trade in the direction of the move since the 09:30 open; exit at 15:59. | **FAIL**: below the bar. |
| 6 | At 12:00, trade in the direction of the move since the 09:30 open; exit at 15:59. Use a stop at a quarter of the average 09:30–16:00 range over the last 20 days. | **FAIL**: below the bar. This was the closest lead by hand (+0.06R). |

### Checks

- If ideas 3 and 4 come back as the same rules as [`examples/rules/`](../examples/rules), discovery
  should give exactly 956 and 1,563 trades, the pinned results in `tests/test_reproduce_h1h2.py`. If
  a chat writes a different rule, its numbers are reported as they are.
- If a chat expresses idea 1 or 2 anyway, that's reported as a finding. The prompt isn't changed to
  force a refusal.
- Every outcome is reported, including the ones that don't match this table.
