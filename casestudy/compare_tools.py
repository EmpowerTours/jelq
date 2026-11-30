#!/usr/bin/env python3
"""Score jq, gojq, jaq and Jelq on the case-study dataset against an exact Fraction oracle.

Usage: python3 compare_tools.py data/deposits-2026-11-30.ndjson   (needs ../bench/bin from bench/fetch.sh)
"""

from __future__ import annotations

import collections
import json
import subprocess
import sys
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIN = HERE.parent / "bench" / "bin"
FLOOR = {"naive": "($p / $x.D | floor)", "exact-idiom": "(($p - ($p % $x.D)) / $x.D)"}
TOTALS = (
    'reduce (inputs | select(.formula == "rate")) as $x ({}; '
    ".[$x.vault_symbol] += (($x.shares * $x.D - $x.assets * $x.N) / $x.N))"
)


def classify_program(floor_expr: str) -> str:
    return (
        "reduce inputs as $x ({}; ($x.assets * $x.N) as $p | " + floor_expr + " as $fl | "
        '.[$x.vault_symbol + " " + (if $x.shares == $fl then "down" elif $x.shares == $fl + 1 '
        'then "up" else "neither" end)] += 1)'
    )


def main() -> None:
    data = sys.argv[1]
    with open(data) as f:
        recs = [json.loads(line) for line in f]
    want_cls: collections.Counter[str] = collections.Counter()
    want_tot: dict[str, Fraction] = collections.defaultdict(Fraction)
    for r in recs:
        a, n, d, sh = r["assets"], r["N"], r["D"], r["shares"]
        fl = a * n // d
        c = "down" if sh == fl else "up" if sh == fl + 1 else "neither"
        want_cls[f"{r['vault_symbol']} {c}"] += 1
        if c != "neither" and r["formula"] == "rate":
            want_tot[r["vault_symbol"]] += Fraction(sh * d - a * n, n)
    total = len(recs)
    for tool in ["jq-1.7", "jq-1.8.2", "gojq-0.12.20", "jaq-3.2.0"]:
        best = (0, "-")
        for name, fl in FLOOR.items():
            p = subprocess.run(
                [str(BIN / tool), "-c", "-n", classify_program(fl), data], capture_output=True, text=True, check=False
            )
            if p.returncode == 0:
                got = collections.Counter(json.loads(p.stdout))
                right = sum(min(got[k], want_cls[k]) for k in want_cls)
                best = max(best, (right, name))
        p = subprocess.run([str(BIN / tool), "-c", "-n", TOTALS, data], capture_output=True, text=True, check=False)
        tots = json.loads(p.stdout, parse_float=Decimal, parse_int=Decimal) if p.returncode == 0 else {}
        exact = bool(tots) and all(Fraction(str(tots.get(v, 0))) == want_tot[v] for v in want_tot)
        worst = max(abs(Fraction(str(tots.get(v, 0))) - want_tot[v]) / want_tot[v] for v in want_tot)
        print(
            f"{tool:13} direction correct {best[0]}/{total} ({best[1]})  totals exact: {exact}  worst rel. error {float(worst):.2e}"
        )
    jelq = subprocess.run(
        [sys.executable, str(HERE.parent / "jelq.py"), "-f", str(HERE / "programs" / "3-per-vault.jelq"), data],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    got_j = {
        j["vault"]: Fraction(str(j["depositors_net_gain_base_units"]))
        for j in (json.loads(s, parse_float=Decimal) for s in jelq.splitlines())
    }
    cls_j = subprocess.run(
        [sys.executable, str(HERE.parent / "jelq.py"), "-f", str(HERE / "programs" / "1-reproduce-minting.jelq"), data],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    label = {"rounded down (ERC-4626 recommendation)": "down", "rounded up (favors depositor)": "up"}
    got_c = collections.Counter(
        {
            f"{j['key']['vault']} {label.get(j['key']['minted'], 'neither')}": j["value"]
            for j in map(json.loads, cls_j.splitlines())
        }
    )
    right = sum(min(got_c[k], want_cls[k]) for k in want_cls)
    print(
        f"{'jelq':13} direction correct {right}/{total}  rate-vault totals exact: {all(got_j[v] == want_tot[v] for v in want_tot)}"
    )


if __name__ == "__main__":
    main()
