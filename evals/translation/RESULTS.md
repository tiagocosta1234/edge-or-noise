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

### Plan for v2, written on 7 Dec 2026 before running it

The plan above won't work as written: under v0 every dev case was already correct, so dev can't show
whether a fix for the gap-fade miss works, and the held-out case that failed has now been read. So v2 is
tried on a second case set, `cases-2.toml`, written before any run of it. Its dev cases reword the
failure ("the same distance on the other side", "risk equal to reward") and add breakout ideas; its
held-out cases are fresh text but not blind, because they were written after seeing the failure.

v2 must be a general instruction about stops and R targets, not a patch keyed to the demo-3 wording.
It passes only if, compared with v1 on both case files:

- false acceptances stay at 0, and
- no case that v1 got right becomes wrong.

If demo-3 turns correct under v2, that is reported, but it is not evidence on its own: the case has been
seen.

v2 was frozen at commit 74ce5e0 (branch `prompt-v2`, prompt hash `ad0602c8`) before any run on
`cases-2.toml`. Its wording quotes none of the case texts. From here on the v2 text doesn't change.

## Prompt v1: the opening-range breakout

v1 adds the `opening_range_breakout` signal, which changes the prompt and the reply schema. Prompt hash
`617013e6…`, same model and digest, run on 7 Dec 2026.

On `cases.toml` ([file](scored/2026-12-07-qwen3-30b-a3b-prompt-617013e6-all.jsonl)):

| split | cases | correct | wrong rule | false refusal | false acceptance | error |
|---|---|---|---|---|---|---|
| dev | 8 | 8 | 0 | 0 | 0 | 0 |
| held-out | 8 | 7 | 0 | 1 | 0 | 0 |

Every case has the same outcome as under v0: adding the breakout didn't hurt any existing translation.
`demo-3-gap-fade` is still a false refusal.

On `cases-2.toml` ([file](scored/cases-2/2026-12-07-qwen3-30b-a3b-prompt-617013e6-all.jsonl)):

| split | cases | correct | wrong rule | false refusal | false acceptance | error |
|---|---|---|---|---|---|---|
| dev | 6 | 5 | 0 | 1 | 0 | 0 |
| held-out | 4 | 4 | 0 | 0 | 0 | 0 |

All three breakout ideas the language can express were translated, and all three breakout ideas the language can't express (an RSI
filter, a retest entry, a volume filter) were refused. Two of the three reworded gap fades were
translated, including "the same distance on the other side of my entry". The miss was
`fade-gap-risk-equals-reward`, which states a 1R target ("risk equal to reward") without describing the
stop. This run was stopped once overnight after 7 cases and resumed with `--resume`.

## Prompt v2: price levels as distances from the entry. Did not pass

v2 adds two general instructions: work out a stop or target given as a price level as a distance from
the entry before calling it inexpressible (a target at the anchor is 1R with an `anchor` stop, when the
anchor is on the profit side), and measure a stop distance with no stated starting price from the entry,
reporting that as a choice. Prompt hash `ad0602c8…`, frozen at 74ce5e0 before any run on `cases-2.toml`.

On `cases.toml` ([file](scored/2026-12-07-qwen3-30b-a3b-prompt-ad0602c8-all.jsonl)):

| split | cases | correct | wrong rule | false refusal | false acceptance | error |
|---|---|---|---|---|---|---|
| dev | 8 | 8 | 0 | 0 | 0 | 0 |
| held-out | 8 | 8 | 0 | 0 | 0 | 0 |

On `cases-2.toml` ([file](scored/cases-2/2026-12-07-qwen3-30b-a3b-prompt-ad0602c8-all.jsonl)):

| split | cases | correct | wrong rule | false refusal | false acceptance | error |
|---|---|---|---|---|---|---|
| dev | 6 | 5 | 1 | 0 | 0 | 0 |
| held-out | 4 | 4 | 0 | 0 | 0 | 0 |

**Against the pass rule above, v2 fails.** False acceptances stayed at 0, but one case v1 got right
became wrong: `orb-15-long-only-points` ("any time before 11:00"). v2 wrote `entry_until = "10:59"`
instead of `"11:00"`, and listed it as a choice: "to strictly capture 'before 11:00'". `entry_until` is
already exclusive, so 11:00 is right and 10:59 drops the 10:59 bar. The error has nothing to do with
stops or targets, which is all v2 changed; at temperature 0 a different prompt can still move an
unrelated answer. The rule was written to catch any regression, whatever its cause, so it counts.

What v2 did fix: `demo-3-gap-fade` and `fade-gap-risk-equals-reward` were both translated correctly. The
first has been seen and the second is a dev case, so neither is evidence that v2 generalizes; held-out
was already 4/4 under v1 on the second set.

So v2 is not merged, and the translator stays on v1. The `prompt-v2` branch is kept as the record. A v3
would have to keep v2's instructions and also say plainly that `entry_until` is exclusive ("before
11:00" is `entry_until = "11:00"`), which is again tuning on a case that has been seen. It would need
new cases, written before any run, to show anything.

### What these numbers can and can't say

26 cases in all, one model, temperature 0, one run per prompt. A one-case change is within what
rewording a prompt can do by itself. The eval is a regression check that a prompt change doesn't break
translations, not a measurement of how good the translator is.

## Prompt v3: plan and pass rule, written on 9 Dec 2026 before v3 existed

v3 keeps v2's two instructions about stops and targets given as price levels, and adds one general fix
to the rule language's description: the breakout's entry window ends just before `entry_until`, which
is already how the engine works (a break is a bar starting in [range_end, entry_until)). The fix
describes the field; it quotes no case text and isn't tied to any one time.

That fix is aimed at a case that has been seen (`orb-15-long-only-points`), so a third set,
`cases-3.toml`, was written before v3 and before any run of it: four new wordings of where the entry
window ends, two reworded gap fades, and two ideas that must be refused. Like cases-2, it's fresh text
but not blind.

v1 (the prompt on `main`) is run on `cases-3.toml` too, as the baseline. v3 passes only if, compared
with v1 on all three case files:

- false acceptances stay at 0, and
- no case that v1 got right becomes wrong.

`orb-15-long-only-points` and the gap fades v2 fixed are reported, but they've been seen, so they aren't
evidence on their own. With 8 new cases, one case is 12.5 points; a pass means "no regression found",
not "v3 is better".

v3 was frozen on branch `prompt-v3` (prompt hash `6f53c90d`) before any run of any case file. From here
on the v3 text doesn't change. The v1 baseline on `cases-3.toml` uses prompt hash `617013e6`.

## Prompt v3 results: did not pass

Run on 9–10 Dec 2026, local `qwen3:30b-a3b`, temperature 0, prompt hash `6f53c90d` against v1 `617013e6`.

On `cases-3.toml`, v1 ([file](scored/cases-3/2026-12-09-qwen3-30b-a3b-prompt-617013e6-cases-3-all.jsonl)):

| split | cases | correct | wrong rule | false refusal | false acceptance | error |
|---|---|---|---|---|---|---|
| dev | 4 | 4 | 0 | 0 | 0 | 0 |
| held-out | 4 | 3 | 1 | 0 | 0 | 0 |

On `cases-3.toml`, v3 ([file](scored/cases-3/2026-12-10-qwen3-30b-a3b-prompt-6f53c90d-cases-3-all.jsonl)):

| split | cases | correct | wrong rule | false refusal | false acceptance | error |
|---|---|---|---|---|---|---|
| dev | 4 | 3 | 1 | 0 | 0 | 0 |
| held-out | 4 | 2 | 1 | 0 | 1 | 0 |

On `cases-2.toml`, v3 ([file](scored/cases-2/2026-12-10-qwen3-30b-a3b-prompt-6f53c90d-cases-2-all.jsonl)): 9/10, the same total as v1.
On `cases.toml`, v3 ([file](scored/2026-12-10-qwen3-30b-a3b-prompt-6f53c90d-cases-all.jsonl)): 16/16, v1 15/16.

**Against the pass rule, v3 fails on both counts.**

- **One false acceptance:** `orb-exit-back-inside-range` ("exit as soon as a bar closes back inside the
  range") can't be written in the rule language, and v1 refused it. v3 turned it into a rule with an
  `anchor` stop and said so in its notes ("rather than waiting for bar to close inside range"). Noting
  the difference doesn't make it a refusal.
- **Three cases v1 got right became wrong:**
  - `orb-15-long-only-points`, the case v3 was written for: still `entry_until = "10:59"` for "before
    11:00", with the same reasoning as v2 ("to exclude the bar that ends at 11:00").
  - `orb-late-range-short-before-1400`: `"13:59"` for "before 14:00", the same mistake on a new wording.
  - `fade-gap-stop-mirrors-target`: an `anchor` stop with a 1R target, which puts the stop on the wrong
    side for a fade, where v1 had it right.

The added sentence that `entry_until` is exclusive didn't change the model's answer: it still reads
"before 11:00" as "the bar must close before 11:00" and subtracts a minute. On the stop and target side,
v2's instructions fixed two gap fades (`demo-3-gap-fade`, `fade-gap-risk-equals-reward`) and
`fade-gap-stop-as-far-as-target`, but broke a third and opened one false acceptance.

So v3 is not merged, the translator stays on v1, and the `prompt-v3` branch is kept as the record.
Three prompt changes in a row have now moved unrelated answers. More rewording on the same 34 seen cases
would be tuning on the test. If the `entry_until` misreading is fixed, the better place is the rule
language itself (for example, accept an inclusive "last entry bar" field), with new cases written first.
