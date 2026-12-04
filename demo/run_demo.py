"""Run the six pre-registered demo ideas through the local agent, saving each run's output.

From the repo root: .venv/Scripts/python demo/run_demo.py .   (about 45 min on a CPU; Ollama must be running)
"""

import contextlib
import io
import sys
import time
from pathlib import Path

from edge_or_noise.__main__ import main

root = Path(sys.argv[1])
out_dir = root / "demo" / "runs"
out_dir.mkdir(parents=True, exist_ok=True)
for n in range(1, 7):
    text = (root / "demo" / "prompts" / f"idea{n}.txt").read_text(encoding="utf-8").strip()
    argv = ["idea", text, "--local", "--yes", "--config", str(root / "demo/edge.toml"), "--rules-dir", "demo/rules"]
    buf = io.StringIO()
    t0 = time.time()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            code = main(argv)
        except Exception as e:  # record it and go on to the next idea
            code = f"exception: {type(e).__name__}: {e}"
    log = f'$ python -m edge_or_noise idea "{text}" --local --yes --config demo/edge.toml --rules-dir demo/rules\n'
    log += buf.getvalue() + f"\n[exit {code}, {time.time() - t0:.0f} s]\n"
    (out_dir / f"idea{n}.txt").write_text(log, encoding="utf-8")
    print(f"idea {n}: exit {code}", flush=True)
