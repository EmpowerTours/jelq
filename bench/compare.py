#!/usr/bin/env python3
"""Correctness comparison: Jelq vs jq 1.7, jq 1.8.2, gojq, jaq on big-integer NDJSON tasks.

Every expected answer is computed independently with Python int (the oracle),
never by Jelq. Each tool gets its own idiomatic program. Outcomes:

  exact   value equals the oracle (numeric comparison; 1e+30 vs 1000...0 counts as equal)
  ERROR   non-zero exit: the tool refused loudly (acceptable, nothing silently wrong)
  WRONG   exit 0 but a different value: silent corruption (the failure that matters)
  n/a     the tool has no reasonable way to express the task

Usage: python3 bench/compare.py  ->  writes bench/results/correctness.{json,md}
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.set_int_max_str_digits(0)  # the oracle must handle any size

HERE = Path(__file__).resolve().parent
BIN = HERE / "bin"
JELQ = [sys.executable, str(HERE.parent / "jelq.py")]
TOOLS = ["jelq", "jq-1.7", "jq-1.8.2", "gojq-0.12.20", "jaq-3.2.0"]
JQ_FAMILY = TOOLS[1:]

P53 = 2**53
U256 = 2**256 - 1
WEI = 10**18
BIG = int("9" * 5000)


@dataclass
class Case:
    name: str
    why: str
    lines: list[str]
    expected: list[Any]  # Python values, ints exact
    jelq: str
    jq: str | list[str] | None  # alternatives: each jq-family tool is scored on its best one
    jq_args: list[str] = field(default_factory=list)
    override: dict[str, str | None] = field(default_factory=dict)
    refuse: bool = False  # no exact answer exists: the correct behavior is a loud refusal
    jelq_groups: bool = False  # Jelq emits one {"key","value"} line per group; harness folds to one object


def rec(**kw: Any) -> str:
    return json.dumps(kw)


CASES = [
    Case("passthrough 2^53+1", "snowflake / tx IDs printed unchanged", [rec(id=P53 + 1)], [P53 + 1], ".id", ".id"),
    Case(
        "compare 2^53+1 > 2^53",
        "filtering on large IDs or amounts",
        [rec(a=P53 + 1)],
        [True],
        f".a > {P53}",
        f".a > {P53}",
    ),
    Case(
        "equality of neighbouring IDs",
        "dedupe / join on snowflake IDs",
        [rec(a=P53 + 1, b=P53)],
        [False],
        ".a == .b",
        ".a == .b",
    ),
    Case("add 1 to 2^53+1", "any arithmetic on a large ID or counter", [rec(a=P53 + 1)], [P53 + 2], ".a + 1", ".a + 1"),
    Case(
        "streamed sum of 3 x (10^18+1) wei",
        "summing wei amounts across records",
        [rec(v=WEI + 1)] * 3,
        [3 * (WEI + 1)],
        "sum(.v)",
        "reduce inputs as $x (0; . + $x.v)",
        ["-n"],
    ),
    Case("uint256 max - 1", "ERC-20 max allowance / balances", [rec(v=U256)], [U256 - 1], ".v - 1", ".v - 1"),
    Case(
        "(10^20+7) * (10^20+9)",
        "price * quantity in base units (non-round: round numbers flatter floats)",
        [rec(a=10**20 + 7, b=10**20 + 9)],
        [(10**20 + 7) * (10**20 + 9)],
        ".a * .b",
        ".a * .b",
    ),
    Case(
        "10^30 mod 7", "bucketing / sharding by large ID", [rec(a=10**30 + 5)], [(10**30 + 5) % 7], ".a % 7", ".a % 7"
    ),
    Case(
        "floor(10^30 / 3)",
        "splitting an amount into shares",
        [rec(a=10**30)],
        [10**30 // 3],
        ".a // 3",
        [".a / 3 | floor", "(.a - .a % 3) / 3"],
    ),  # second form: gojq README's exact-division idiom
    Case(
        "negate -(2^63+1)",
        "signed deltas on 64-bit+ values",
        [rec(a=2**63 + 1)],
        [-(2**63 + 1)],
        "-.a",
        ["(-.a)", "0 - .a"],
    ),  # parens: jaq's CLI reads "-.a" as a flag
    Case(
        "decimal string -> number + 1",
        "amounts shipped as strings (wei, BigInt JSON)",
        [rec(v=str(10**24 + 1))],
        [10**24 + 2],
        "int(.v) + 1",
        ".v | tonumber + 1",
    ),
    Case(
        "number -> string",
        "re-emit IDs as strings for JavaScript consumers",
        [rec(id=P53 + 1)],
        [str(P53 + 1)],
        "str(.id)",
        ".id | tostring",
    ),
    Case(
        "grouped sum by account",
        "per-wallet totals",
        [rec(k="a", v=WEI * 10**6 + 1), rec(k="b", v=1), rec(k="a", v=WEI * 10**6 + 1)],
        [{"a": 2 * (WEI * 10**6 + 1), "b": 1}],
        "sum(.v) by .k",
        "reduce inputs as $x ({}; .[$x.k] += $x.v)",
        ["-n"],
        jelq_groups=True,
    ),
    Case(
        "hex wei string -> number",
        "eth_getBalance / tx.value are hex strings",
        [rec(v=hex(U256))],
        [U256],
        "int(.v)",
        ".v[2:] | explode | reduce .[] as $c (0; . * 16 + (if $c >= 97 then $c - 87 elif $c >= 65 then $c - 55 else $c - 48 end))",
    ),  # hand-written hex decoder: no builtin exists
    Case("5000-digit integer + 1", "no size cap", [f'{{"v":{BIG}}}'], [BIG + 1], ".v + 1", ".v + 1"),
]

# Decimal tasks. Expected values come from fractions.Fraction, so they are exact.
# The last case has no exact decimal answer (1/3): the correct behavior is to refuse.
DECIMAL = [
    Case(
        "average of 10^18+1 and 10^18+2",
        "mean of two wei amounts = ...001.5",
        [rec(v=WEI + 1), rec(v=WEI + 2)],
        [Decimal(WEI) + Decimal("1.5")],
        "sum(.v) |> map(. / 2)",
        "reduce inputs as $x (0; . + $x.v) / 2",
        ["-n"],
    ),
    Case(
        "sum of 0.1 + 0.2 (decimal dollars)",
        "prices sent as decimal JSON numbers",
        ['{"v":0.1}', '{"v":0.2}'],
        [Decimal("0.3")],
        "sum(.v)",
        "reduce inputs as $x (0; . + $x.v)",
        ["-n"],
    ),
    Case(
        "1e+21 + 1 (JavaScript JSON.stringify output)",
        "JS writes integers >= 10^21 as 1e+21",
        ['{"v":1e+21}'],
        [10**21 + 1],
        ".v + 1",
        ".v + 1",
    ),
    Case(
        "sum of ten 0.1 payments",
        "micro-payments add up to exactly 1",
        ['{"v":0.1}'] * 10,
        [Decimal(1)],
        "sum(.v)",
        "reduce inputs as $x (0; . + $x.v)",
        ["-n"],
    ),
    Case("19.99 x 3", "price * quantity", ['{"p":19.99,"q":3}'], [Decimal("59.97")], ".p * .q", ".p * .q"),
    Case("0.07 x 100 (dollars -> cents)", "unit conversion", ['{"v":0.07}'], [Decimal(7)], ".v * 100", ".v * 100"),
    Case(
        "123456789012345678.91 + 0.01",
        "large balance with cents",
        ['{"v":123456789012345678.91}'],
        [Decimal("123456789012345678.92")],
        ".v + 0.01",
        ".v + 0.01",
    ),
    Case(
        '"0.10" string price x 3',
        "prices shipped as strings",
        ['{"p":"0.10"}'],
        [Decimal("0.30")],
        "num(.p) * 3",
        ".p | tonumber * 3",
    ),
    Case(
        "1 / 3 (no exact decimal exists)",
        "must refuse, or round only when asked",
        ['{"a":1,"b":3}'],
        [],
        ".a / .b",
        ".a / .b",
        refuse=True,
    ),
]


def to_exact(v: Any) -> Any:
    """Python value -> Decimal-numbers for exact numeric comparison."""
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, Decimal):
        return v
    if isinstance(v, list):
        return [to_exact(x) for x in v]
    return {k: to_exact(x) for k, x in v.items()}


def parse_exact(line: str) -> Any:
    return json.loads(line, parse_int=Decimal, parse_float=Decimal)


def short(s: str, n: int = 140) -> str:
    return s if len(s) <= n else f"{s[:20]}…{s[-14:]} ({len(s)} chars)"


def run_tool(tool: str, case: Case, path: Path) -> dict[str, Any]:
    if tool == "jelq":
        cmd, prog = JELQ + [case.jelq, str(path)], case.jelq
    else:
        progs = case.override.get(tool, case.jq)
        if progs is None:
            return {"outcome": "n/a", "program": None, "detail": "no builtin for this"}
        if isinstance(progs, list):  # score the best idiom: exact > ERROR > WRONG
            tries = [run_one(tool, case, path, p) for p in progs]
            return min(
                tries, key=lambda r: {"exact": 0, "refused": 0, "ERROR": 1, "WRONG": 2, "APPROX": 2}[r["outcome"]]
            )
        return run_one(tool, case, path, progs)
    return run_one(tool, case, path, prog, cmd)


def run_one(tool: str, case: Case, path: Path, prog: str, cmd: list[str] | None = None) -> dict[str, Any]:
    if cmd is None:
        cmd = [str(BIN / tool), "-c", *case.jq_args, prog, str(path)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
    res: dict[str, Any] = {"program": prog, "exit": p.returncode, "stdout": short(p.stdout.strip())}
    if case.refuse:
        if p.returncode != 0:
            res.update(outcome="refused", detail=short(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else ""))
        else:
            res.update(outcome="APPROX", detail=f"got {short(p.stdout.strip())}")
        return res
    if p.returncode != 0:
        res.update(outcome="ERROR", detail=short(p.stderr.strip().splitlines()[-1] if p.stderr.strip() else ""))
        return res
    try:
        got = [parse_exact(l) for l in p.stdout.splitlines() if l.strip()]
    except ValueError as e:
        res.update(outcome="WRONG", detail=f"unparseable output: {e}")
        return res
    if tool == "jelq" and case.jelq_groups:  # shape only; values untouched
        got = [{g["key"]: g["value"] for g in got}]
    ok = got == to_exact(case.expected)
    res.update(outcome="exact" if ok else "WRONG", detail="" if ok else f"got {short(p.stdout.strip())}")
    return res


def main() -> None:
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, case in enumerate(CASES + DECIMAL):
            path = Path(tmp) / f"case{i}.ndjson"
            path.write_text("\n".join(case.lines) + "\n")
            row = {"case": case.name, "why": case.why, "integer": case in CASES, "tools": {}}
            for tool in TOOLS:
                row["tools"][tool] = run_tool(tool, case, path)
            results.append(row)
            print(f"{case.name:38}", "  ".join(f"{t}:{row['tools'][t]['outcome']}" for t in TOOLS))

    out = HERE / "results"
    out.mkdir(exist_ok=True)
    (out / "correctness.json").write_text(json.dumps(results, indent=1))
    mark = {
        "exact": "✅ exact",
        "refused": "✅ refused",
        "ERROR": "⚠️ error",
        "WRONG": "❌ **wrong**",
        "APPROX": "≈ approximated",
        "n/a": "— n/a",
    }
    head = ["| Task | " + " | ".join(TOOLS) + " |", "|---|" + "---|" * len(TOOLS)]
    ints = [r for r in results if r["integer"]]
    md = ["### A. Exact answer is an integer", ""] + head
    for r in ints:
        md.append(f"| {r['case']} | " + " | ".join(mark[r["tools"][t]["outcome"]] for t in TOOLS) + " |")
    md += ["", "### B. Decimal amounts (expected values from fractions.Fraction)", ""] + head
    for r in results:
        if not r["integer"]:
            md.append(f"| {r['case']} | " + " | ".join(mark[r["tools"][t]["outcome"]] for t in TOOLS) + " |")
    for label, rows in (("A", ints), ("B", [r for r in results if not r["integer"]])):
        md += [
            "",
            f"### Totals for table {label}",
            "",
            "| Tool | correct | loud error | silently wrong / approximated | n/a |",
            "|---|---|---|---|---|",
        ]
        for t in TOOLS:
            c = [r["tools"][t]["outcome"] for r in rows]
            md.append(
                f"| {t} | {c.count('exact') + c.count('refused')} | {c.count('ERROR')} | "
                f"{c.count('WRONG') + c.count('APPROX')} | {c.count('n/a')} |"
            )
    md += ["", "### Wrong and error outputs", ""]
    for r in results:
        for t in TOOLS:
            x = r["tools"][t]
            if x["outcome"] in ("WRONG", "ERROR", "APPROX"):
                md.append(f"- **{r['case']}** / {t} `{x['program']}` → {x['outcome']}: {x['detail']}")
    (out / "correctness.md").write_text("\n".join(md) + "\n")


if __name__ == "__main__":
    main()
