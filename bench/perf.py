#!/usr/bin/env python3
"""Performance comparison: wall time, peak memory, and whether each result is correct.

Dataset: N NDJSON wei-scale transfer records (amounts up to 10^24, 1000 accounts).
For every run the output is checked against a Python-int oracle, so a fast
wrong answer is reported as wrong, not as fast.

Usage: python3 bench/perf.py [N] [DATA_DIR]  ->  bench/results/perf.{json,md}
Run it under the machine's heavy-job queue; it is CPU-bound for a few minutes.
"""

from __future__ import annotations

import json
import os
import random
import selectors
import statistics
import subprocess
import sys
import tempfile
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.set_int_max_str_digits(0)

HERE = Path(__file__).resolve().parent
BIN = HERE / "bin"
JELQ = [sys.executable, str(HERE.parent / "jelq.py")]
TOOLS = ["jelq", "jq-1.7", "jq-1.8.2", "gojq-0.12.20", "jaq-3.2.0"]
REPS = 3
THRESHOLD = 5 * 10**23

PROGRAMS = {
    "filter+project": {
        "jelq": ([], f"filter(.amount > {THRESHOLD}) |> map({{id: .id, amount: .amount}})"),
        "jq": ([], f"select(.amount > {THRESHOLD}) | {{id, amount}}"),
    },
    "streamed sum": {
        "jelq": ([], "sum(.amount)"),
        "jq": (["-n"], "reduce inputs as $x (0; . + $x.amount)"),
    },
    "grouped sum (1000 keys)": {
        "jelq": ([], "sum(.amount) by .acct"),
        "jq": (["-n"], "reduce inputs as $x ({}; .[$x.acct] += $x.amount)"),
    },
}


def generate(path: Path, n: int, seed: int = 143) -> dict[str, Any]:
    """Write the dataset and return oracle answers computed with Python int."""
    rng = random.Random(seed)
    total, groups, kept, kept_sum = 0, {}, 0, 0
    with path.open("w") as f:
        for i in range(n):
            amount = rng.randrange(10**24)
            acct = f"0x{rng.randrange(1000):040x}"
            f.write(
                f'{{"id":"{1_400_000_000_000_000_000 + i}","acct":"{acct}","amount":{amount},"block":{20_000_000 + i // 50}}}\n'
            )
            total += amount
            groups[acct] = groups.get(acct, 0) + amount
            if amount > THRESHOLD:
                kept, kept_sum = kept + 1, kept_sum + amount
    return {"filter+project": (kept, kept_sum), "streamed sum": total, "grouped sum (1000 keys)": groups}


def exact_int(x: Any) -> int | None:
    """Output number -> exact int; None if not an integer value (e.g. 1.5). Never via a 28-digit context."""
    if type(x) is int:
        return x
    if type(x) is Decimal and x.is_finite() and x == int(x):  # Decimal == int compares exactly
        return int(x)
    return None


def check(name: str, tool: str, out_path: Path, oracle: Any) -> bool:
    rows = [json.loads(l, parse_float=Decimal) for l in out_path.open() if l.strip()]
    if name == "filter+project":
        amounts = [exact_int(r["amount"]) for r in rows]
        return None not in amounts and (len(rows), sum(amounts)) == oracle
    if name == "streamed sum":
        return len(rows) == 1 and exact_int(rows[0]) == oracle
    got = {g["key"]: g["value"] for g in rows} if tool == "jelq" else rows[0]
    return {k: exact_int(v) for k, v in got.items()} == oracle


def command(tool: str, name: str, data: Path) -> list[str]:
    args, prog = PROGRAMS[name]["jelq" if tool == "jelq" else "jq"]
    if tool == "jelq":
        return JELQ + [prog, str(data)]
    return [str(BIN / tool), "-c", *args, prog, str(data)]


def timed(cmd: list[str], out_path: Path) -> tuple[float, int]:
    """Wall seconds and peak RSS (KB) via GNU time."""
    with tempfile.NamedTemporaryFile("r", suffix=".time") as tf, out_path.open("w") as out:
        t = time.perf_counter()
        p = subprocess.run(
            ["/usr/bin/time", "-f", "%M", "-o", tf.name, *cmd],
            stdout=out,
            stderr=subprocess.PIPE,
            timeout=1800,
            check=False,
        )
        wall = time.perf_counter() - t
        if p.returncode != 0:
            raise RuntimeError(f"{cmd[0]} failed: {p.stderr.decode()[-300:]}")
        return wall, int(Path(tf.name).read_text().split()[-1])


def first_output_latency(tool: str, flags: list[str]) -> float | None:
    """Seconds until the first result appears while stdin is still open (None = not within 3 s)."""
    cmd = JELQ + [".id"] if tool == "jelq" else [str(BIN / tool), "-c", *flags, ".id"]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert p.stdin and p.stdout
        time.sleep(0.5)  # let the interpreter start before the clock runs
        t = time.perf_counter()
        p.stdin.write(b'{"id":9007199254740993}\n')
        p.stdin.flush()
        sel = selectors.DefaultSelector()
        sel.register(p.stdout, selectors.EVENT_READ)
        return time.perf_counter() - t if sel.select(timeout=3) else None
    finally:
        p.kill()
        p.wait()


def main() -> None:
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000
    data_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(tempfile.gettempdir())
    data = data_dir / f"transfers_{n}.ndjson"
    print(f"generating {n} records -> {data}", flush=True)
    oracle = generate(data, n)
    size_mb = data.stat().st_size / 1e6

    runs: list[dict[str, Any]] = []
    out_path = data_dir / "perf_out.ndjson"
    for name in PROGRAMS:
        for tool in TOOLS:
            walls, rss = [], []
            for _ in range(REPS):
                w, m = timed(command(tool, name, data), out_path)
                walls.append(w)
                rss.append(m)
            ok = check(name, tool, out_path, oracle[name])
            r = {
                "program": name,
                "tool": tool,
                "wall_s": statistics.median(walls),
                "walls": walls,
                "peak_rss_mb": max(rss) / 1024,
                "correct": ok,
                "cmd": command(tool, name, data)[-2],
            }
            runs.append(r)
            print(
                f"{name:24} {tool:14} {r['wall_s']:7.2f}s  {r['peak_rss_mb']:7.1f} MB  {'exact' if ok else 'WRONG'}",
                flush=True,
            )

    # Memory vs stream length: streamed sum on 1/10 of the data.
    small = data_dir / f"transfers_{n // 10}.ndjson"
    generate(small, n // 10)
    scaling = {}
    for tool in TOOLS:
        _, m_small = timed(command(tool, "streamed sum", small), out_path)
        scaling[tool] = (
            m_small / 1024,
            next(r["peak_rss_mb"] for r in runs if r["tool"] == tool and r["program"] == "streamed sum"),
        )

    latency = {}
    for tool, flags in [
        ("jelq", []),
        ("jq-1.8.2", []),
        ("jq-1.8.2", ["--unbuffered"]),
        ("gojq-0.12.20", []),
        ("jaq-3.2.0", []),
    ]:
        latency[f"{tool} {' '.join(flags)}".strip()] = first_output_latency(tool, flags)

    machine = subprocess.run(
        ["sh", "-c", "grep -m1 'model name' /proc/cpuinfo | cut -d: -f2"], capture_output=True, text=True, check=False
    ).stdout.strip()
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    (out / "perf.json").write_text(
        json.dumps(
            {
                "n": n,
                "size_mb": size_mb,
                "machine": machine,
                "runs": runs,
                "rss_scaling": scaling,
                "first_output_s": latency,
            },
            indent=1,
        )
    )
    md = [
        f"{n:,} records, {size_mb:.0f} MB, {machine}, {os.cpu_count()} threads, median of {REPS} runs.",
        "",
        "| Program | Tool | Time | Records/s | Peak RSS | Output |",
        "|---|---|---|---|---|---|",
    ]
    for r in runs:
        md.append(
            f"| {r['program']} | {r['tool']} | {r['wall_s']:.2f} s | {n / r['wall_s']:,.0f} | "
            f"{r['peak_rss_mb']:.0f} MB | {'✅ exact' if r['correct'] else '❌ **wrong**'} |"
        )
    md += [
        "",
        f"Peak RSS of streamed sum, {n // 10:,} vs {n:,} records (flat = streaming):",
        "",
        "| Tool | small | 10x | ",
        "|---|---|---|",
    ]
    for t, (a, b) in scaling.items():
        md.append(f"| {t} | {a:.0f} MB | {b:.0f} MB |")
    md += [
        "",
        "Time to first result while stdin is still open (pipe, no EOF):",
        "",
        "| Tool / flags | First output |",
        "|---|---|",
    ]
    for k, v in latency.items():
        md.append(f"| {k} | {'%.0f ms' % (v * 1000) if v is not None else 'none within 3 s (buffered)'} |")
    (out / "perf.md").write_text("\n".join(md) + "\n")
    data.unlink()
    small.unlink()
    out_path.unlink()


if __name__ == "__main__":
    main()
