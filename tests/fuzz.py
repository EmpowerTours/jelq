#!/usr/bin/env python3
"""Grammar-based fuzzer for Jelq.

Generates random programs (well-formed from the grammar, plus raw token soup)
and random NDJSON records, and checks invariants that must hold for *every*
program and input:

  1. The only exception that escapes is JelqError (no raw Python errors).
  2. Every output value is a Jelq value: no float, no NaN, no foreign type.
  3. Output text decodes back to an equal value (encode/decode round trip).
  4. Running the same program on the same input twice gives the same output.

Usage: python3 tests/fuzz.py [N_PROGRAMS] [SEED]   (default 2000, 1)
Exit status 1 and a minimal repro on the first violation.
"""

from __future__ import annotations

import random
import sys
import traceback
from decimal import Decimal
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jelq import JelqError, decode_record, encode_record, equal, run_lines, typeof

FIELDS = ["a", "b", "c", "items", "name", "t"]
BUILTINS = {
    "int": 1,
    "num": 1,
    "str": 1,
    "hex": 1,
    "abs": 1,
    "round": 2,
    "div": 3,
    "length": 1,
    "keys": 1,
    "has": 2,
    "type": 1,
    "shift": 2,
    "test": 2,
    "split": 2,
    "join": 2,
    "startswith": 2,
    "endswith": 2,
    "lower": 1,
    "upper": 1,
    "fromdate": 1,
    "todate": 1,
}
BINOPS = ["+", "-", "*", "/", "//", "%", "==", "!=", "<", "<=", ">", ">=", "and", "or", "??"]


class Gen:
    def __init__(self, rng: random.Random) -> None:
        self.r = rng

    def number(self) -> str:
        r = self.r
        kind = r.random()
        if kind < 0.4:
            return str(r.choice([0, 1, 2, 3, 7, 10, 100, 2**53 + 1, 10**30 + 7, 2**256 - 1]))
        if kind < 0.7:
            return f"{r.randint(0, 10**6)}.{r.randint(0, 10**4):0{r.randint(1, 6)}d}"
        if kind < 0.85:
            return f"{r.randint(1, 9)}e{r.choice(['', '+', '-'])}{r.randint(0, 40)}"
        return str(r.getrandbits(r.choice([8, 64, 160])))

    def string(self) -> str:
        return self.r.choice(
            [
                '""',
                '"a"',
                '"0x1f"',
                '"12.50"',
                '"-7"',
                '"2026-11-30T12:00:00Z"',
                '"2026-11-30"',
                '"a,b,,c"',
                '"[0-9]+"',
                '"é\\n"',
                '"x"',
                '","',
            ]
        )

    def expr(self, depth: int, acc: bool) -> str:
        r = self.r
        if depth <= 0 or r.random() < 0.25:
            return r.choice(
                [
                    self.number,
                    self.string,
                    lambda: r.choice(["true", "false", "null", "."]),
                    lambda: "." + r.choice(FIELDS),
                    lambda: f".[{r.randint(-3, 3)}]",
                    lambda: "$acc" if acc else ".",
                ]
            )()
        d = depth - 1
        choice = r.random()
        if choice < 0.35:
            return f"({self.expr(d, acc)} {r.choice(BINOPS)} {self.expr(d, acc)})"
        if choice < 0.45:
            return f"{r.choice(['-', 'not '])}{self.expr(d, acc)}"
        if choice < 0.55:
            return f"if {self.expr(d, acc)} then {self.expr(d, acc)} else {self.expr(d, acc)}"
        if choice < 0.65:
            return "[" + ", ".join(self.expr(d, acc) for _ in range(r.randint(0, 3))) + "]"
        if choice < 0.72:
            keys = r.sample(FIELDS, r.randint(0, 3))
            return "{" + ", ".join(f"{k}: {self.expr(d, acc)}" for k in keys) + "}"
        if choice < 0.8:
            return f"{self.expr(d, acc)}.{r.choice(FIELDS)}"
        name = r.choice(list(BUILTINS))
        if name == "test":  # the pattern must be a string literal
            return f"test({self.expr(d, acc)}, {self.string()})"
        return f"{name}(" + ", ".join(self.expr(d, acc) for _ in range(BUILTINS[name])) + ")"

    def stage(self) -> str:
        r, e = self.r, self.expr
        by = f" by {e(2, False)}" if r.random() < 0.3 else ""
        return r.choice(
            [
                lambda: f"filter({e(3, False)})",
                lambda: f"map({e(3, False)})",
                lambda: f"expand({e(3, False)})",
                lambda: f"take({r.randint(0, 5)})",
                lambda: e(3, False),
                lambda: f"acc {e(3, True)} with {e(2, False)}{by}",
                lambda: f"scan {e(3, True)} with {e(2, False)}{by}",
                lambda: f"{r.choice(['sum', 'min', 'max'])}({e(2, False)}){by}",
                lambda: f"count{by}",
            ]
        )()

    def program(self) -> str:
        if self.r.random() < 0.1:  # token soup: must be a clean parse error or a valid program
            toks = [
                "|>",
                "(",
                ")",
                "[",
                "]",
                "{",
                "}",
                ".",
                ",",
                ":",
                "acc",
                "with",
                "by",
                "if",
                "then",
                "else",
                "$acc",
                "$x",
                "-",
                "+",
                "//",
                "??",
                "1.5",
                "1e9",
                "007",
                '"s"',
                "map",
                "take",
            ]
            return " ".join(self.r.choice(toks) for _ in range(self.r.randint(1, 12)))
        return " |> ".join(self.stage() for _ in range(self.r.randint(1, 4)))

    def value(self, depth: int = 2) -> str:
        r = self.r
        if depth <= 0 or r.random() < 0.5:
            return r.choice([self.number, self.string, lambda: r.choice(["true", "false", "null"])])()
        if r.random() < 0.5:
            return "[" + ",".join(self.value(depth - 1) for _ in range(r.randint(0, 3))) + "]"
        keys = r.sample(FIELDS, r.randint(0, 4))
        return "{" + ",".join(f'"{k}":{self.value(depth - 1)}' for k in keys) + "}"


def _check_values(v: Any) -> None:
    t = typeof(v)  # raises on foreign types such as float
    if t == "number":
        assert type(v) is Decimal and v.is_finite(), v
    elif t == "array":
        for x in v:
            _check_values(x)
    elif t == "object":
        for x in v.values():
            _check_values(x)


def run_once(prog: str, lines: list[str]) -> tuple[list[str], str | None]:
    out: list[str] = []
    try:
        for v in run_lines(prog, lines):
            _check_values(v)
            text = encode_record(v)
            assert equal(decode_record(text), v), f"round trip changed {text}"
            out.append(text)
            if len(out) > 1000:
                break
    except JelqError as e:
        return out, f"JelqError: {e}"
    return out, None


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    n = int(args[0]) if args else 2000
    seed = int(args[1]) if len(args) > 1 else 1
    rng = random.Random(seed)
    gen = Gen(rng)
    stats = {"ok": 0, "jelq_error": 0}
    for i in range(n):
        prog = gen.program()
        lines = [gen.value() for _ in range(rng.randint(0, 6))]
        try:
            first = run_once(prog, lines)
            second = run_once(prog, lines)
            assert first == second, "non-deterministic output"
        except Exception:  # noqa: BLE001 - the point is to catch anything that is not JelqError
            print(f"VIOLATION at case {i} (seed {seed})\nprogram: {prog!r}\ninput:   {lines!r}")
            traceback.print_exc()
            return 1
        stats["jelq_error" if first[1] else "ok"] += 1
    print(f"{n} programs, seed {seed}: {stats['ok']} ran clean, {stats['jelq_error']} clean Jelq errors, 0 violations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
