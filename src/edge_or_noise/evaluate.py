"""Translation eval: how well a model turns ideas into rules, scored against known answers.

    python -m edge_or_noise.evaluate [--model qwen3:30b-a3b] [--split dev|heldout|all]

Each case in ``evals/translation/cases.toml`` is an idea with a known outcome: the correct rule, or a
refusal because the rule language can't express it. Translating sees no market data and no results, and
this module only calls ``agent.translate``: it never locks a rule, writes a rule file or touches a trial
log. So running it spends no trials.

It runs only local models (Ollama), so it can't call a paid API by accident. Each case gets one of:

- ``correct``: the right rule, or a refusal where one was expected
- ``wrong_rule``: a rule, but not the expected one
- ``false_refusal``: refused an idea the language can express
- ``false_acceptance``: wrote a rule for an idea it can't express. The worst outcome, because it
  quietly tests something other than the idea. Always reported on its own line.
- ``error``: no usable reply

Every run records the model, its digest, a hash of the translation prompt and a hash of the cases file,
so a score always says which prompt and which cases it belongs to.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import tomllib
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import agent
from .rules import RuleError, normalize

OUTCOMES = ("correct", "wrong_rule", "false_refusal", "false_acceptance", "error")
SPLITS = ("dev", "heldout")
CASES = Path("evals") / "translation" / "cases.toml"
SCORED = Path("evals") / "translation" / "scored"


def body(rule: dict[str, Any]) -> dict[str, Any]:
    """The part of a rule that decides what trades: everything but [meta] and the format number."""
    return {k: v for k, v in rule.items() if k not in ("meta", "format")}


def load_cases(path: str | Path = CASES) -> list[dict[str, Any]]:
    """Read and check the cases file. Each expected rule must be valid in the rule language."""
    cases: list[dict[str, Any]] = tomllib.loads(Path(path).read_text(encoding="utf-8")).get("case", [])
    seen: set[str] = set()
    for c in cases:
        cid = c.get("id", "?")
        if cid in seen:
            raise ValueError(f"duplicate case id {cid!r}")
        seen.add(cid)
        if c.get("split") not in SPLITS:
            raise ValueError(f"case {cid}: split must be one of {SPLITS}")
        if c.get("expect") == "rule":
            try:
                c["expected"] = body(normalize(c["rule"]))
            except (RuleError, KeyError) as e:
                raise ValueError(f"case {cid}: the expected rule is invalid: {e}") from e
        elif c.get("expect") == "refuse":
            if "rule" in c:
                raise ValueError(f"case {cid}: a refusal case can't have a rule")
            c["expected"] = None
        else:
            raise ValueError(f"case {cid}: expect must be 'rule' or 'refuse'")
    return cases


def file_hash(path: str | Path) -> str:
    """Hash with line endings normalized, so a Windows checkout gives the same hash as Linux."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def prompt_hash() -> str:
    return hashlib.sha256(agent.SYSTEM_TRANSLATE.encode()).hexdigest()


def schema_hash() -> str:
    """The JSON schema the reply must match. It's built from the rule language, so a new signal or stop
    type changes it even when the prompt text doesn't."""
    return hashlib.sha256(json.dumps(agent.output_schema(), sort_keys=True).encode()).hexdigest()


def score(case: dict[str, Any], t: agent.Translation) -> str:
    expected = case["expected"]
    if expected is None:
        return "correct" if not t.expressible else "false_acceptance"
    if not t.expressible or t.rule is None:
        return "false_refusal"
    return "correct" if body(t.rule) == expected else "wrong_rule"


def run_case(case: dict[str, Any], backend: agent.Backend) -> dict[str, Any]:
    t0 = time.monotonic()
    out: dict[str, Any] = {"id": case["id"], "split": case["split"], "expect": case["expect"]}
    try:
        t = agent.translate(case["idea"], backend=backend)
    except agent.AgentError as e:
        out.update(outcome="error", error=str(e))
    else:
        out.update(
            outcome=score(case, t),
            attempts=t.attempts,
            differences=t.differences,
            rule=body(t.rule) if t.rule is not None else None,
        )
        if out["outcome"] == "wrong_rule":
            out["expected"] = case["expected"]
    out["seconds"] = round(time.monotonic() - t0, 1)
    return out


def summarize(results: list[dict[str, Any]]) -> dict[str, Any]:
    by_split: dict[str, Any] = {}
    for split in sorted({r["split"] for r in results}):
        rs = [r for r in results if r["split"] == split]
        counts = Counter(r["outcome"] for r in rs)
        by_split[split] = {"cases": len(rs), **{o: counts.get(o, 0) for o in OUTCOMES}}
    return by_split


def evaluate(
    cases: list[dict[str, Any]],
    backend: agent.Backend,
    header: dict[str, Any],
    out_path: Path | None = None,
    progress: Callable[[dict[str, Any]], None] | None = None,
    done: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Run every case through ``backend``. With ``out_path``, results are written as they come, one JSON
    line each after a header line, so an interrupted run keeps what it finished.

    ``done`` holds the cases an interrupted run already finished, read back from ``out_path``. Those are
    skipped, and the rest are appended after a ``resume`` line, so the file shows the run was resumed.
    """
    results: list[dict[str, Any]] = list(done or [])
    finished = {r["id"] for r in results}
    f = out_path.open("a" if done is not None else "w", encoding="utf-8", newline="\n") if out_path else None
    try:
        if f:
            if done is None:
                f.write(json.dumps({"kind": "header", **header}) + "\n")
            else:
                resumed = {
                    "time": datetime.now(UTC).isoformat(timespec="seconds"),
                    "skipped": len(finished),
                    "schema_sha256": header.get("schema_sha256", ""),
                }
                f.write(json.dumps({"kind": "resume", **resumed}) + "\n")
        for case in cases:
            if case["id"] in finished:
                continue
            r = run_case(case, backend)
            results.append(r)
            if f:
                f.write(json.dumps({"kind": "case", **r}) + "\n")
                f.flush()
            if progress:
                progress(r)
        if f:
            f.write(json.dumps({"kind": "summary", "by_split": summarize(results)}) + "\n")
    finally:
        if f:
            f.close()
    return results


def read_run(path: str | Path) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    """(header, finished cases, complete?) from a results file."""
    lines = [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]
    if not lines or lines[0].get("kind") != "header":
        raise ValueError(f"{path}: not an eval results file (no header line)")
    header = {k: v for k, v in lines[0].items() if k != "kind"}
    cases = [{k: v for k, v in x.items() if k != "kind"} for x in lines if x.get("kind") == "case"]
    return header, cases, any(x.get("kind") == "summary" for x in lines)


def table(summary: dict[str, Any]) -> str:
    lines = ["| split | cases | " + " | ".join(OUTCOMES) + " |", "|---|---|" + "---|" * len(OUTCOMES)]
    for split, s in summary.items():
        lines.append(f"| {split} | {s['cases']} | " + " | ".join(str(s[o]) for o in OUTCOMES) + " |")
    return "\n".join(lines)


def main(argv: list[str] | None = None, backend: agent.Backend | None = None) -> int:
    p = argparse.ArgumentParser(description="Score a local model's translations against known answers.")
    p.add_argument("--model", default=agent.DEFAULT_LOCAL_MODEL, help="Ollama model (local only)")
    p.add_argument("--split", choices=[*SPLITS, "all"], default="dev")
    p.add_argument("--cases", default=str(CASES))
    p.add_argument("--out-dir", default=str(SCORED))
    p.add_argument("--resume", metavar="FILE", help="finish an interrupted run: same model, prompt and cases")
    a = p.parse_args(argv)

    done: list[dict[str, Any]] | None = None
    if a.resume:
        old, done, complete = read_run(a.resume)
        if complete:
            print(f"{a.resume} is already complete; nothing to resume.", file=sys.stderr)
            return 2
        a.model, a.split = old["model"], old["split"]

    cases = [c for c in load_cases(a.cases) if a.split == "all" or c["split"] == a.split]
    backend = backend or agent.OllamaBackend(a.model)
    digest = backend.digest() if isinstance(backend, agent.OllamaBackend) else ""
    now = datetime.now(UTC)
    header = {
        "time": now.isoformat(timespec="seconds"),
        "model": a.model,
        "model_digest": digest,
        "prompt_sha256": prompt_hash(),
        "schema_sha256": schema_hash(),
        "cases_sha256": file_hash(a.cases),
        "split": a.split,
    }
    if a.resume:
        # Runs started before the schema hash was recorded don't have it; the resume line records it.
        pinned = ("model_digest", "prompt_sha256", "schema_sha256", "cases_sha256")
        changed = [k for k in pinned if k in old and old[k] != header[k]]
        if changed:
            print(f"can't resume {a.resume}: {', '.join(changed)} changed since it started", file=sys.stderr)
            return 2
        out = Path(a.resume)
    else:
        slug = a.model.replace(":", "-").replace("/", "-")
        out_dir = Path(a.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = Path(a.cases).stem  # two case files run on the same day must not share a name
        out = out_dir / f"{now:%Y-%m-%d}-{slug}-prompt-{header['prompt_sha256'][:8]}-{stem}-{a.split}.jsonl"
        if out.exists():
            print(f"{out} exists: a run is never overwritten. Use --resume, or move it.", file=sys.stderr)
            return 2

    def show(r: dict[str, Any]) -> None:
        print(f"{r['id']}: {r['outcome']} ({r['seconds']} s)", flush=True)

    results = evaluate(cases, backend, header, out, show, done)
    summary = summarize(results)
    print()
    print(table(summary))
    fa = sum(s["false_acceptance"] for s in summary.values())
    print(f"\nFalse acceptances (inexpressible ideas turned into rules): {fa}")
    print(f"Written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
