# Translation eval: results

One section per prompt version. Each run's file in [`scored/`](scored) has every case's outcome, the
model's caveats and the rule it wrote, plus the hashes that tie it to one prompt, one reply schema and
one set of cases.

## Prompt v0, the prompt of release 0.2.1 (baseline)

Run with `qwen3:30b-a3b` under Ollama, digest `ad815644918f…cb37226`, on 6 and 7 Dec 2026, all 16
cases ([file](scored/2026-12-06-qwen3-30b-a3b-prompt-652e1121-all.jsonl)). Prompt hash `652e1121…`.

| split | cases | correct | wrong rule | false refusal | false acceptance | error |
|---|---|---|---|---|---|---|
| dev | 8 | 8 | 0 | 0 | 0 | 0 |
| held-out | 8 | 7 | 0 | 1 | 0 | 0 |

**No false acceptances.** All six ideas the language can't express were refused, and nothing was
approximated.

**One false refusal: `demo-3-gap-fade`**, the same idea the model refused in the
[six-idea demo](../../demo/RESULTS.md), with the same wording and the same reasons. It read "stop the same
distance on the other side" as the other side of yesterday's close, and said the language has no stop
there and no target at a price level. The language does have both: an `anchor` stop and a 1R target,
which the prompt describes for exactly this case. Two other cases with the same rule shape were
translated correctly: `gap-fade-2r` (dev) and `fade-10am-move` (held-out). So the miss looks tied to this
wording, which doesn't say what "the other side" is the other side of, not to the rule shape.

**The run was interrupted once.** It was stopped after 3 cases to free the machine, and resumed at
00:02 UTC on 7 Dec with `--resume`. The model digest, the prompt and the cases were unchanged, and the
file's `resume` line records the restart. That line also holds the reply schema's hash, because the run
started before runs recorded it. The code that builds the schema didn't change between the run's start
and its resume.

Translations took 1.5 to 9.5 minutes each on this machine (an RX 5700 XT plus CPU).

### What comes next

The breakout signal will be prompt v1, and it changes the prompt and the schema. v1 gets scored on all
16 cases to check it doesn't hurt translations that already worked. A fix aimed at the demo-3 miss will
be v2, tuned on dev only and scored once on held-out. With 8 held-out cases, one case is 12.5 points, so
no single change will be called an improvement on that alone.
