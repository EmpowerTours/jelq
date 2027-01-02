#!/usr/bin/env python3
"""Speed and memory next to jelq.py, jq and jaq, on this machine. The records of the first three jobs and the
right answers come from Jelq's own bench/perf.py, which works them out with Python's whole numbers; a tool's
answer is checked before its time is reported.

Usage: python3 check/bench.py JELQ_REPO BINARY [N] [REPS] [TOOL ...]     (a TOOL is the path of a jq or jaq)
"""

import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from decimal import Decimal
from pathlib import Path

REPO, BINARY = Path(sys.argv[1]).resolve(), str(Path(sys.argv[2]).resolve())
N = int(sys.argv[3]) if len(sys.argv) > 3 else 1_000_000
REPS = int(sys.argv[4]) if len(sys.argv) > 4 else 3
sys.path.insert(0, str(REPO / "bench"))
import perf

TOOLS = {"jelq in Blood": [BINARY], "jelq.py": [sys.executable, str(REPO / "jelq.py")]} | {
    Path(t).name: [t, "-c"] for t in sys.argv[5:]
}
JOBS = {
    "filter and reshape": ("transfers", *perf.PROGRAMS["filter+project"].values()),
    "one sum (wei)": ("transfers", *perf.PROGRAMS["streamed sum"].values()),
    "sum by 1,000 accounts": ("transfers", *perf.PROGRAMS["grouped sum (1000 keys)"].values()),
    "one sum (prices)": ("prices", ([], "sum(.price)"), (["-n"], "reduce inputs as $x (0; . + $x.price)")),
    "price times quantity, by shop": (
        "prices",
        ([], "sum(.price * .qty) by .shop"),
        (["-n"], "reduce inputs as $x ({}; .[$x.shop] += $x.price * $x.qty)"),
    ),
}


def prices(path, n):
    rng, total, groups = random.Random(5), 0, {}
    with path.open("w") as f:
        for i in range(n):
            cents, qty, shop = rng.randrange(1, 100_000), rng.randrange(1, 9), f"s{rng.randrange(50)}"
            f.write(
                f'{{"id":{i},"shop":"{shop}","price":{cents // 100}.{cents % 100:02d},"qty":{qty},"note":"order {i}, caf\\u00e9"}}\n'
            )
            total += cents
            groups[shop] = groups.get(shop, 0) + cents * qty
    return {"one sum (prices)": total, "price times quantity, by shop": groups}


def run(cmd, out):
    with out.open("wb") as f:
        t = time.perf_counter()
        p = subprocess.Popen(cmd, stdout=f)
        peak = [0]

        def watch():
            while p.poll() is None:
                try:
                    for x in Path(f"/proc/{p.pid}/status").read_text().splitlines():
                        if x.startswith("VmHWM"):
                            peak[0] = max(peak[0], int(x.split()[1]))
                except (OSError, ProcessLookupError):
                    return
                time.sleep(0.01)

        th = threading.Thread(target=watch)
        th.start()
        code = p.wait()
        spent = time.perf_counter() - t
        th.join()
    assert code == 0, cmd
    return spent, peak[0] / 1024


def right(job, name, out, want):
    if job in names:
        return perf.check(names[job], "jelq" if name.startswith("jelq") else "jq", out, want)
    rows = [json.loads(x, parse_float=Decimal) for x in out.read_text().splitlines()]
    if job == "one sum (prices)":
        return len(rows) == 1 and rows[0] * 100 == want
    ours = name.startswith("jelq")
    if len(rows) != (len(want) if ours else 1):
        return False
    got = {g["key"]: g["value"] for g in rows} if ours else rows[0]
    return {k: v * 100 for k, v in got.items()} == want


names = {
    "filter and reshape": "filter+project",
    "one sum (wei)": "streamed sum",
    "sum by 1,000 accounts": "grouped sum (1000 keys)",
}
with tempfile.TemporaryDirectory() as d:
    files = {"transfers": Path(d) / "transfers", "prices": Path(d) / "prices"}
    want = perf.generate(files["transfers"], N)
    want |= prices(files["prices"], N)
    print(f"{N:,} records a job; median of {REPS}; {os.cpu_count()} cores")
    print("| Job | Tool | Seconds | Peak memory | Answer |\n|---|---|---|---|---|")
    for job, (data, ours, theirs) in JOBS.items():
        for name, cmd in TOOLS.items():
            flags, prog = ours if name.startswith("jelq") else theirs
            out = Path(d) / "out"
            runs = [run([*cmd, *flags, prog, str(files[data])], out) for _ in range(REPS)]
            ok = right(job, name, out, want[names.get(job, job)])
            print(
                f"| {job} | {name} | {statistics.median(r[0] for r in runs):.2f} | {max(r[1] for r in runs):.0f} MB | {'right' if ok else '**wrong**'} |",
                flush=True,
            )
