# Six-idea demo: results

Run on 6 Dec 2026, 20:09–20:41, two days after the [pre-registration](README.md) was committed. One run,
no reruns. The command was `python demo/run_demo.py .`. The translator was `qwen3:30b-a3b` under
Ollama, digest `ad815644918f…cb37226`, the same digest the pre-registration names. It ran at
temperature 0 with a fixed seed. That doesn't guarantee the same output on another run or machine, and
no second run was made to check.

Everything below can be checked against the files in this folder:

- [`runs/`](runs): the full output of each idea, exactly as printed
- [`rules/`](rules): the rule files the agent wrote and locked
- [`demo-trials.jsonl`](demo-trials.jsonl): the demo's own hash-chained trial log (7 entries; `verify` passes)

The main research log was not touched. It's still 3 entries.

## Scorecard

| # | Idea (short) | Pre-registered | Result | Matches? |
|---|---|---|---|---|
| 1 | Opening range + 20 EMA pullback | Refused | **Refused**: no EMA, no opening range, no pullback wait | ✅ |
| 2 | 15-min range breakout + ADX + 50 EMA | Refused | **Refused**: no ADX, no EMA, no range breakout | ✅ |
| 3 | Gap fade, target prior close, stop same distance | FAIL (hand-run t −0.07) | **Refused**, nothing locked | ❌ |
| 4 | 10:00 vs prior close, enter 15:30 | FAIL (hand-run t −1.39) | **FAIL**: n 959, −1.94 bp, t −1.52 | ✅ |
| 5 | Midday continuation, no stop | FAIL, below the bar | **FAIL**: n 1,041, +5.59 bp, t +2.12 | ✅ |
| 6 | Midday continuation, ¼-range stop | FAIL, below the bar | **FAIL**: n 1,021, +0.058 R, t +1.35 | ✅ |

The bar is t ≥ 4.23: Bonferroni over 2,150 prior trials plus the ones locked here. Discovery only,
2019-10 to 2023-12. Confirmation was never run. Five of six match the pre-registration. No idea
passed, and none was expected to.

## What went wrong

### Idea 3: a false refusal

The model said the rule language has no stop "the same distance on the other side" and no target at
yesterday's close. It does. The rule format the model received says, in the `anchor` stop entry, that
for a gap fade the stop is "the gap's size beyond the entry, and a 1R target is the prior close".
[`examples/rules/gap_fade.toml`](../examples/rules/gap_fade.toml) expresses this exact idea. So this
was the model missing what the instructions said, not a gap in the language.

The refusal path did what it should: nothing was locked and no trial was spent. But the demo's gap
fade never got its verdict, so this run doesn't show the agent reaching the hand-run FAIL for it.

### Idea 4: the trade-count check was mis-specified

The pre-registration expected 956 and 1,563 discovery trades for ideas 3 and 4. That check was wrong
in two ways. Both mistakes are mine, made before the run. See the errata in the README.

The check that does hold, defined after the run: the signal and exit fields the agent wrote match
[`examples/rules/afternoon_momentum.toml`](../examples/rules/afternoon_momentum.toml). On discovery,
both rules give the same 959 trades, the same days and sides, and the same −3,528.5 points net. Their
rule hashes differ (`3101ce3a…` vs `533da11c…`) only because the name, hypothesis and author differ.

The t of −1.52 is close to the hand-run −1.39 but not equal. The engine and the hand-run script
define the prior close differently, as documented in `tests/test_reproduce_h1h2.py`, and this config
skips 83 contract-roll days.

### The model's commentary has errors (the verdicts don't)

After each run the model writes a short commentary. It's labelled "from the model, not a verdict",
and two of the three commentaries misstate the numbers. The correct numbers, from the trial log:

- **Idea 6:**
  - The model reported R values as percentages, so its yearly means are 100× too big. It wrote
    2019 as "−19.94%"; the true value is −0.199 R, and 2023 is −0.052 R.
  - It said the net mean is below the `always_long` baseline. It's above: 0.0575 R vs 0.0240 R.
- **Idea 4:** "2021–2023 negative (mean −4.29 bps)". The −4.29 is 2022 alone. The 2021–23 years are
  −5.11, −4.29 and −3.10 bp.

None of this changed a verdict, because code decides those from the numbers and the model never
does. This is the design working as intended: the model's prose is the least trusted part of the
output, and it's marked that way.

## What this shows, and what it doesn't

It shows:

- Ideas the rule language can't express are refused, not approximated. That held for both idea 1
  and idea 2.
- When the agent writes a rule, the same engine gives the same trades as a hand-written rule for the
  same idea (idea 4).
- A fully local, free model can drive the loop end to end, with every lock and result on record.

It doesn't show:

- Anything new about these ideas. They were tried by hand on this data first, so this is a
  reproduction, not evidence (see the README).
- That a 30B local model translates reliably. It wrongly refused one of the four ideas it could have
  expressed, and its commentary misreads units.

## v1.0: one `propose` session (10 Dec 2026)

Planned in [`docs/v0.3-propose.md`](../docs/v0.3-propose.md) before any code: one `propose --n 3` session
with the local model on this trial log, lock what the translator can express, run discovery, publish
every result, and no second session if the first looks bad. **One change to that plan:** it was set for
17 Dec and ran on 10 Dec at 23:45, because the v1.0 release moved to that night. Nothing else changed.

Command, run once: `python -m edge_or_noise propose --n 3 --local --yes --config demo/edge.toml --rules-dir demo/rules`
(`qwen3:30b-a3b`, digest `ad815644918f…cb37226`). The full output is in
[`runs/propose-session-1.txt`](runs/propose-session-1.txt).

The model saw the three rules locked earlier in this log, each with its discovery numbers and verdict,
and nothing else. It returned **two ideas, not three**, which the prompt allows.

| | Idea, as the model wrote it | Rule | Discovery (2019-10 → 2023-12) | Verdict |
|---|---|---|---|---|
| 1 | Break out of the opening range (09:30–10:00) and enter at the next bar's open (by 10:30), holding until 15:59. | `opening_range_breakout`, range 09:30–10:00, entries until 10:30, no stop, exit 15:59 | n = 799, mean +4.00 bp, t +1.02 | **FAIL** (bar 4.23) |
| 2 | Fade the move from the 10:00 open relative to yesterday's close: if above, sell at 15:30; if below, buy at 15:30. Exit at 15:59. | `direction_vs_prior_close`, signal 10:00, fade, entry 15:30, no stop, exit 15:59 | n = 959, mean +0.30 bp, t +0.24 | **FAIL** (bar 4.23) |

- Both translations match the ideas as written, and the translator listed no differences. Neither
  idea was flagged as a near-duplicate of a locked rule.
- The session added **2 trials: 2,153 → 2,155**. The bar rounds to t 4.23 before and after. With
  2,150 trials counted before this log started, two more barely move it, which is the point of counting
  them.
- Trial log after the session: 11 entries, latest hash `20f1694e564285c7`.

What this shows: `propose` runs end to end on a local model, keeps its ideas inside the rule language,
and every idea it suggested became a counted trial with its verdict on record. What it doesn't show:
whether the model's ideas are any good. Two ideas are not evidence either way. Measuring that needs its
own pre-registered check, planned after v1.0.
