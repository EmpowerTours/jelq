#!/usr/bin/env python3
"""Runs the same programs on the same input through jelq.py (the reference) and the Blood version, and
compares everything a user sees: output bytes, error text and exit status.

Usage: python3 check/diff.py JELQ_REPO BINARY [N] [SEED] [JOBS]

Programs and records come from Jelq's own fuzzer (tests/fuzz.py), and from the generators below, which
go after what a rewrite gets wrong: long numbers, scales, text, dates, JSON syntax and patterns.
"""

import io
import json
import math
import multiprocessing
import os
import random
import re
import signal
import subprocess
import sys
from pathlib import Path

REPO, BINARY = Path(sys.argv[1]).resolve(), str(Path(sys.argv[2]).resolve())
sys.path[:0] = [str(REPO), str(REPO / "tests"), str(Path(__file__).resolve().parent)]
import warnings

warnings.simplefilter("ignore")

import fuzz

import jelq

sys.set_int_max_str_digits(0)


def reference(args, data):
    """jelq.py's own main(), run here: (stdout, stderr, status)."""
    old = sys.stdin, sys.stdout, sys.stderr
    out, err = io.BytesIO(), io.BytesIO()
    sys.stdin = io.TextIOWrapper(io.BytesIO(data))
    sys.stdout = io.TextIOWrapper(out, encoding="utf-8")
    sys.stderr = io.TextIOWrapper(err, encoding="utf-8", errors="backslashreplace")
    try:
        try:
            code = jelq.main(["jelq", *args])
        except Exception as e:  # noqa: BLE001
            code = f"raw {type(e).__name__}"
        sys.stdout.flush()
        sys.stderr.flush()
        return out.getvalue(), err.getvalue(), code
    finally:
        sys.stdin, sys.stdout, sys.stderr = old


def blood(args, data):
    p = subprocess.run([BINARY, *args], input=data, capture_output=True, timeout=30, check=False)
    return p.stdout, p.stderr, p.returncode


def verdict(a, b, args, data):
    """'same', 'known' (a difference the README lists) or 'DIFFERENT'."""
    if a == b:
        return "same"
    text = a[1].decode("utf-8", "replace")
    if a[1:] == b[1:] and a[0] == f"jelq {jelq.__version__}\n".encode() and b[0].startswith(b"jelq-blood "):
        return "known"
    if a[1:] == b[1:] and a[0] == b[0].replace(b"version: 0.3.0", f"version: {jelq.__version__}".encode()):
        return "known"  # the help of a later version
    # jelq.py stops with Python's own InvalidOperation on an exponent of 19 digits or more; the Blood version
    # gives the message meant for it. Both stop.
    if (
        (a[2] == "raw InvalidOperation" or "internal exactness check" in text)
        and b[2] in (1, 2)
        and b"exponent-notation limit" in b[1]
    ):
        return "known"
    # How deep values and programs may be nested depends on Python's stack. The Blood version goes on, or stops
    # in its own words; what was written before is the same.
    if "nested too deeply" in text and a[2] in (1, 2) and b[2] in (0, 1, 2) and b[0].startswith(a[0]):
        return "known"
    if b[2] == 2 and b"is not supported by this version" in b[1]:
        return "known"
    # More than 2,000,000 steps, which takes a count or counts in the pattern that come to that.
    if b[2] == 2 and b"the pattern is too large for this version" in b[1]:
        counts = [int(x) for x in re.findall(r"\{(?:\d*,)?(\d+)", args[-1])]
        if math.prod(counts) * len(args[-1]) > 2_000_000:
            return "known"
    # jelq.py 0.3.0 takes any white space of Unicode for a blank; the Blood version only JSON's own. With that line
    # broken for both, jelq.py has to write the same before it stops.
    if b[2] == 1 and (m := re.match(rb"jelq: input line (\d+): invalid input", b[1])):
        lines = data.split(b"\n")
        k = int(m[1]) - 1
        line = lines[k].decode("utf-8", "replace").strip(" \t\r")
        if line != line.strip():
            c = reference(args, b"\n".join([*lines[:k], b"?"]))
            if c[0] == b[0] and c[2] == 1:
                return "known"
    # A slip in Python's own re: a search that starts with (?a:\\W) or the like looks for its first character
    # without the "a". re.match gets it right, and so must the Blood version.
    if a[2] == b[2] == 0 and not b[1] and b[0] == by_match(args[-1], data):
        return "known"
    return "DIFFERENT"


def by_match(program, data):
    """What `test(., "...")` prints when re.match is tried at every place in turn, instead of re.search."""
    m = re.fullmatch(r'test\(\., (".*")\)', program, re.DOTALL)
    if not m:
        return None
    p = re.compile(json.loads(m[1]))
    texts = [json.loads(line) for line in data.decode("utf-8", "surrogatepass").split("\n") if line.strip()]
    return b"".join(b"true\n" if any(p.match(t, i) for i in range(len(t) + 1)) else b"false\n" for t in texts)


# -- generators


def cut(words):
    return words.split("~")


class Gen(fuzz.Gen):
    """Jelq's grammar fuzzer with nastier leaves."""

    def digits(self, n):
        r = self.r
        k = r.random()
        if k < 0.15:
            return "9" * n
        if k < 0.3:
            return "1" + "0" * (n - 1)
        if k < 0.4:
            return "5" + "0" * (n - 1)
        s = "".join(r.choice("0123456789") for _ in range(n))
        return (str(r.randint(1, 9)) + s)[:n]

    def number(self):
        r = self.r
        k = r.random()
        if k < 0.35:
            return super().number()
        n = r.choice([1, 2, 3, 8, 9, 10, 17, 18, 19, 20, 27, 28, 36, 37, 78, 120])
        whole = self.digits(n)
        if k < 0.55:
            return whole
        frac = self.digits(r.choice([1, 2, 6, 9, 17, 18, 19, 27, 40]))
        if r.random() < 0.3:
            frac = "0" * r.randint(1, 20) + frac
        if r.random() < 0.3:
            whole = "0"
        if k < 0.85:
            return f"{whole}.{frac}"
        e = r.choice(["", "+", "-"]) + str(r.choice([0, 1, 2, 5, 9, 18, 19, 30, 77, 300]))
        return f"{whole[:5]}{r.choice(['', '.' + frac[:6]])}{r.choice('eE')}{e}"

    def small(self):
        return str(
            self.r.choice([0, 1, 2, 3, 5, 8, 9, 17, 18, 19, 20, 27, 40, -1, -2, -9, -18, -30, "2.0", "0.5", "1e1"])
        )

    def string(self):
        r = self.r
        if r.random() < 0.5:
            return super().string()
        return r.choice(
            [
                json.dumps(self.number()),
                json.dumps("-" + self.number()),
                json.dumps(hex(r.getrandbits(r.choice([4, 31, 60, 64, 160, 256, 300])))),
                '"0x"',
                '"0X1F"',
                '"0xAbC"',
                '"007"',
                '"-0"',
                '"1."',
                '"1e5"',
                '"+1"',
                '" 1"',
                '"1\\n"',
                json.dumps(f"{r.randint(0, 9999):04d}-{r.randint(0, 13):02d}-{r.randint(0, 32):02d}"),
                json.dumps(
                    f"{r.choice([1, 99, 1600, 1900, 1969, 1970, 2000, 2024, 2100, 9999]):04d}-{r.randint(1, 12):02d}-{r.randint(1, 31):02d}"
                    f"{r.choice('Tt T')}{r.randint(0, 24):02d}:{r.randint(0, 60):02d}"
                    + r.choice(
                        ["", f":{r.randint(0, 60):02d}", f":{r.randint(0, 59):02d}.{self.digits(r.randint(1, 20))}"]
                    )
                    + r.choice(["Z", "z", "", "+00:00", "-23:59", "+05:30", "+24:00", "+05:60", "Z "])
                ),
                '"straße ŉ ﬁ İI ΑΣ Σ ὈΔΥΣΣΕΎΣ."',
                '"\\ud800"',
                '"\\udc00\\ud800"',
                '"\\ud83d\\ude00"',
                '"日本語\u0661\u0662"',
                '"a\\u0000b"',
                '"\\u007f\\u0085\\u00a0\\u2028"',
                '"it\'s"',
                '"\\"q\\" \'"',
                '"\\\\"',
                '"ab ab ab"',
                '"ab"',
                '" "',
            ]
        )

    def expr(self, depth, acc):
        r = self.r
        if depth > 0 and r.random() < 0.2:
            d = depth - 1
            e = lambda: self.expr(d, acc)
            return r.choice(
                [
                    lambda: f"round({self.num(d, acc)}, {self.small()})",
                    lambda: f"div({self.num(d, acc)}, {self.num(d, acc)}, {self.small()})",
                    lambda: f"shift({self.num(d, acc)}, {self.small()})",
                    lambda: (
                        f"({self.num(d, acc)} {r.choice(['+', '-', '*', '/', '//', '%', '<', '<=', '==', '!='])} {self.num(d, acc)})"
                    ),
                    lambda: f"hex(abs(int(round({self.num(d, acc)}, 0))))",
                    lambda: f"todate({self.num(d, acc)})",
                    lambda: f"todate({r.randint(-62135596801, 253402300800)}{r.choice(['', '.5', '.000', '.120'])})",
                    lambda: f"fromdate({self.string()})",
                    lambda: f"[{e()}, {e()}][{self.small()}]",
                    lambda: f'{{"k": {e()}, a: {e()}}} {r.choice(["==", "!="])} {{a: {e()}, k: {e()}}}',
                ]
            )()
        return super().expr(depth, acc)

    def num(self, depth, acc):
        r = self.r
        k = r.random()
        if depth <= 0 or k < 0.6:
            return ("-" if r.random() < 0.3 else "") + self.number()
        if k < 0.8:
            return f"({self.num(depth - 1, acc)} {r.choice(['+', '-', '*', '//', '%'])} {self.num(depth - 1, acc)})"
        return r.choice([".a", ".b", "num(.name ?? 0)", "$acc" if acc else ".", "length(. ?? [])"])


def gen_fuzz(r):
    g = (Gen if r.random() < 0.75 else fuzz.Gen)(r)
    prog = g.program()
    return [prog], "\n".join(g.value() for _ in range(r.randint(0, 6))).encode("utf-8", "surrogatepass"), None


def gen_arith(r):
    """One calculation on two long numbers, twice as likely to be worth rounding."""
    g = Gen(r)
    a, b = g.number(), g.number()
    sa, sb = r.choice(["", "-"]), r.choice(["", "-"])
    if r.random() < 0.3:  # an exact quotient, or a tie
        x = int(g.digits(r.randint(1, 40)))
        y = 2 ** r.randint(0, 60) * 5 ** r.randint(0, 30) * r.choice([1, 1, 3, 7])
        a, b = str(x * r.choice([1, 3, 7, y])), str(y)
    n = r.randint(-30, 60)
    prog = "[.a + .b, .a - .b, .a * .b, .a < .b, .a == .b, -.a, abs(.b), str(.a), round(.a, .n), shift(.b, .n), int(round(.b, 0))]"
    k = r.random()
    if k < 0.3:
        prog = ".a / .b"
    elif k < 0.55:
        prog = "[.a // .b, .a % .b, div(.a, .b, .n)]"
    return [prog], f'{{"a":{sa}{a},"b":{sb}{b},"n":{n}}}\n'.encode(), None


def gen_fold(r):
    """Running totals and groups over many records, keys written in different ways."""
    g = Gen(r)
    keys = [
        "1",
        "1.0",
        "1.00",
        "10e-1",
        "100",
        "1e2",
        '"1"',
        '"a"',
        '"\\u0061"',
        "null",
        "true",
        "[1,2]",
        "[1.0,2]",
        '{"x":1,"y":2}',
        '{"y":2.0,"x":1}',
        "0",
        "-0",
        "0.000",
        "-0.0e5",
        "123456789012345678901234567890",
        "123456789012345678901234567890.0",
        '"é"',
        "{}",
        "[]",
    ]
    lines = [
        f'{{"k":{r.choice(keys)},"v":{r.choice(["", "-"])}{g.number()},"s":{g.string()}}}'
        for _ in range(r.randint(0, 25))
    ]
    by = r.choice(["", " by .k", " by .k", " by [.k, .v > 0]", " by {a: .k}", " by type(.k)"])
    body = r.choice(
        [
            "sum(.v)",
            "count",
            "min(.v)",
            "max(.v)",
            "min(.s)",
            "max(.s)",
            "acc $acc + .v with 0",
            "scan $acc + .v with 0",
            "scan {n: $acc.n + 1, s: $acc.s + .v, last: .s} with {n: 0, s: 0, last: null}",
            "acc [$acc, .v] with null",
            "scan if $acc == null or .v > $acc then .v else $acc with null",
            'scan $acc + str(.v) with ""',
            "acc $acc * 2 + .v with 1",
            "sum(.v * .v)",
            "sum(if .v > 0 then .v else 0)",
        ]
    )
    pre = r.choice(
        ["", "", "filter(.v > 0) |> ", "take(7) |> ", "map({k: .k, v: .v, s: .s}) |> ", "expand([., .]) |> "]
    )
    post = r.choice(
        [
            "",
            "",
            " |> take(3)",
            " |> map(.value ?? .)",
            " |> count",
            " |> take(0) |> count",
            " |> expand([., .]) |> take(3)",
            " |> scan $acc + 1 with 0",
            " |> map(1 / 3) |> take(1)",
        ]
    )
    return (
        [pre + body + by + post],
        ("\n".join(lines) + r.choice(["", "\n", "\n\n"])).encode("utf-8", "surrogatepass"),
        None,
    )


BITS = [
    "{",
    "}",
    "[",
    "]",
    ",",
    ":",
    '"',
    "\\",
    "u",
    "n",
    "d83d",
    "\\u",
    "\\ud83d",
    "\\ude00",
    "\\n",
    "\\x",
    "0",
    "1",
    "-",
    ".",
    "e",
    "E",
    "+",
    "5",
    "true",
    "false",
    "null",
    "NaN",
    "Infinity",
    "-Infinity",
    "nul",
    " ",
    "\t",
    "\r",
    "\x0b",
    "\x0c",
    "\x1c",
    "\x85",
    "\u00a0",
    "\u3000",
    "\ufeff",
    "a",
    "é",
    "😀",
    "\x01",
    "\x7f",
    "1e5",
    "1e10000",
    "1e10001",
    "0e-10001",
    "12345678901234567890",
    "0.10",
    '"a"',
    '"a":',
    '{"a":1',
    "[1",
    "]]",
    "1e99999999999999999999",
]


def gen_json(r):
    """Text that is nearly JSON."""
    if r.random() < 0.5:
        g = Gen(r)
        s = list(g.value(3))
        for _ in range(r.randint(0, 3)):
            i = r.randrange(len(s) + 1)
            k = r.random()
            if k < 0.4:
                s[i:i] = [r.choice(BITS)]
            elif k < 0.8 and s:
                del s[min(i, len(s) - 1)]
            else:
                s[i:i] = [r.choice([" ", "\t", "\r"])]
        t = "".join(s)
    else:
        t = "".join(r.choice(BITS) for _ in range(r.randint(1, 10)))
    data = t.encode("utf-8", "surrogatepass")
    if r.random() < 0.15:
        i = r.randrange(len(data) + 1)
        data = (
            data[:i]
            + bytes(
                r.choice([0x80, 0xBF, 0xC0, 0xC2, 0xE0, 0xE2, 0xED, 0xF0, 0xF4, 0xF5, 0xFF])
                for _ in range(r.randint(1, 3))
            )
            + data[i:]
        )
    return (
        ["."],
        r.choice([b"", b"", b"", b"\n", b" \n\n"])
        + b'{"ok":1}\n' * r.randint(0, 2)
        + data
        + r.choice([b"", b"\n", b"\n1\n"]),
        None,
    )


SOUP = [
    "filter(",
    "map(",
    "expand(",
    "take(",
    "sum(",
    "count",
    "min(",
    "acc",
    "scan",
    "with",
    "by",
    "|>",
    "(",
    ")",
    "[",
    "]",
    "{",
    "}",
    ".",
    ".a",
    '."x y"',
    ".a.b",
    "a",
    ":",
    ",",
    "$acc",
    "$x",
    "$",
    "if",
    "then",
    "else",
    "and",
    "or",
    "not",
    "??",
    "?",
    "|",
    "==",
    "=",
    "<",
    "<=",
    "!=",
    "!",
    "+",
    "-",
    "*",
    "/",
    "//",
    "%",
    "1",
    "0",
    "007",
    "1_000",
    "1__0",
    "1_",
    "1.5",
    "1._5",
    "1.5_0",
    "1e5",
    "1e",
    "1e+5",
    "1e99999",
    "0_1",
    '"s"',
    '"',
    '"\\x"',
    '"\\"',
    "# c\n",
    "\n",
    "\t",
    "\u00a0",
    "é",
    "true",
    "false",
    "null",
    "round(",
    "length(",
    "test(",
    "int",
    "keys()",
    "div(1,2)",
    "\\",
    "'",
    "&",
    "x.y",
]


def gen_soup(r):
    """Token soup, and good programs with a token gone wrong."""
    if r.random() < 0.5:
        prog = r.choice(["", " "]).join(r.choice(SOUP) for _ in range(r.randint(1, 9)))
    else:
        s = Gen(r).program()
        i = r.randrange(len(s) + 1)
        prog = s[:i] + r.choice(SOUP) + s[i + r.randint(0, 3) :]
    return ["--", prog], b'{"a":1,"b":[1,2]}\n', None


ATOMS = [
    "a",
    "b",
    "c",
    "A",
    "é",
    "É",
    "ß",
    "ſ",
    "s",
    "K",
    "k",
    "ı",
    "i",
    "İ",
    "µ",
    "0",
    "9",
    "_",
    " ",
    ".",
    "\\d",
    "\\D",
    "\\w",
    "\\W",
    "\\s",
    "\\S",
    "[ab]",
    "[^ab]",
    "[a-c]",
    "[^a-c\\d]",
    "[\\w-]",
    "[]a]",
    "[^]a]",
    "[a-]",
    "\\b",
    "\\B",
    "^",
    "$",
    "\\A",
    "\\Z",
    "\\x61",
    "\\u00e9",
    "\\n",
    "\\.",
    "\\-",
    "\\101",
    "\\0",
    "[\\b]",
    "[\\101]",
    "x",
    "\n",
    "٣",
    "[α-ω]",
    "[K-Z]",
    "[^\\W\\d_]",
]
QUANT = [
    "",
    "",
    "",
    "",
    "*",
    "+",
    "?",
    "*?",
    "+?",
    "??",
    "{2}",
    "{1,2}",
    "{0,2}?",
    "{,2}",
    "{1,}",
    "{2,1}",
    "*+",
    "++",
    "?+",
    "{1,3}+",
    "{",
    "{a}",
    "{}",
    "**",
]
GROUPS = [
    "(%s)",
    "(%s)",
    "(?:%s)",
    "(?P<n>%s)",
    "(?=%s)",
    "(?!%s)",
    "(?<=%s)",
    "(?<!%s)",
    "(?>%s)",
    "(?i:%s)",
    "(?s:%s)",
    "(?-i:%s)",
    "(?a:%s)",
    "(?m:%s)",
    "(?x: %s # c\n)",
    "(?#%s)",
    "(%s)\\1",
    "(?P<m>%s)(?P=m)",
    "(%s)?(?(1)a|b)",
    "(%s)?(?(1)a)",
]
BROKEN = [
    "(",
    ")",
    "[",
    "\\",
    "(?",
    "(?P",
    "(?P<",
    "(?P<1>a)",
    "(?P<n>",
    "(?P<a\u0301>a)",
    "(?P<\u0301a>a)",
    "(?P<²>a)",
    "(?P<ª٣>a)",
    "(?P<٣>a)",
    "(?P=zz)",
    "(?<a)",
    "(?L)",
    "(?i",
    "(?ix-",
    "(?i-i:a)",
    "(?au:a)",
    "(?z)",
    "(?-)",
    "\\8",
    "\\1",
    "\\x1",
    "\\u12",
    "\\q",
    "[z-a]",
    "[\\d-z]",
    "[a",
    "a{99999999999}",
    "(?(1)a|b|c)",
    "(?(0)a)",
    "(?(9)a)",
    "(?(q)a)",
    "a(?i)b",
    "(?#",
    "\\N{DASH}",
    "\\777",
    "[\\8]",
]


def pattern(r, depth):
    parts = []
    for _ in range(r.randint(0 if depth < 2 else 1, 3)):
        p = r.choice(ATOMS) if depth <= 0 or r.random() < 0.55 else r.choice(GROUPS) % pattern(r, depth - 1)
        parts.append(p + r.choice(QUANT))
    s = "".join(parts)
    if r.random() < 0.2:
        s += "|" + pattern(r, depth - 1)
    return s


def gen_regex(r):
    p = r.choice(["", "", "", "(?i)", "(?m)", "(?s)", "(?x)", "(?a)", "(?ia)", "(?im)"]) + pattern(r, 2)
    if r.random() < 0.06:
        i = r.randrange(len(p) + 1)
        p = p[:i] + r.choice(BROKEN) + p[i:]
    alphabet = [
        "a",
        "b",
        "c",
        "A",
        "B",
        "é",
        "É",
        "ß",
        "ſ",
        "s",
        "S",
        "K",
        "k",
        "K",
        "ı",
        "I",
        "i",
        "İ",
        "µ",
        "μ",
        "0",
        "9",
        "_",
        " ",
        "\n",
        "-",
        "x",
        "٣",
        "σ",
        "ς",
        "Σ",
        "\x1c",
        "日",
    ]
    lines = [
        json.dumps("".join(r.choice(alphabet) for _ in range(r.randint(0, 8))), ensure_ascii=False) for _ in range(8)
    ]
    return ["--", f"test(., {json.dumps(p, ensure_ascii=False)})"], "\n".join(lines).encode(), None


def gen_text(r):
    chars = lambda n: "".join(
        chr(
            r.choice(
                [
                    r.randrange(0x20, 0x7F),
                    r.randrange(0xA0, 0x600),
                    r.randrange(0x1E00, 0x2200),
                    r.randrange(0x10400, 0x10480),
                    r.choice([0x3A3, 0x3C3, 0x130, 0xDF, 0x2E, 0x27, 0xAD, 0x345, 0x1F88, 0xFB00, 0x1C4]),
                ]
            )
        )
        for _ in range(r.randint(0, n))
    )
    s, t = chars(12), chars(2)
    if r.random() < 0.15:  # where a capital sigma ends a word it has another small letter
        s = "".join(r.choice("\u03a3\u03a3Aa.' \u00ad1\u0345") for _ in range(r.randint(1, 5)))
    prog = r.choice(
        [
            "[lower(.s), upper(.s), length(.s)]",
            "split(.s, .t)",
            "join(split(.s, .t), .t) == .s",
            "[startswith(.s, .t), endswith(.s, .t), .s < .t, .s + .t]",
            "{k: .}[.s]",
            "num(.s)",
            "fromdate(.s)",
            ".s + 1",
            "[.s, .t] |> expand(.) |> count by lower(.)",
        ]
    )
    return [prog], json.dumps({"s": s + r.choice(["", t]), "t": t}, ensure_ascii=r.random() < 0.3).encode(), None


def gen_long(r):
    """Numbers of hundreds to thousands of digits, where multiplication and division change method."""

    def num():
        n = r.choice([50, 300, 1000, 3600, 4000, 6300, 7000, 9000, 14000, 22000, 40000])
        n = max(1, n + r.randint(-20, 20))
        k = r.random()
        if k < 0.15:
            return "9" * n
        if k < 0.3:
            return "1" + "0" * (n - 1)
        if k < 0.45:
            return ("1" + "0" * r.randint(1, 60)) * (n // 30) + "1"
        if k < 0.55:
            return "9" * (n // 2) + "0" * (n // 2) + "9"
        return str(r.randint(1, 9)) + "".join(r.choices("0123456789", k=n - 1))

    def point(s):
        if r.random() < 0.6:
            return s
        i = r.randint(1, len(s))
        return s[:i] + ("." + s[i:] if s[i:] else "")

    a, b = num(), num()
    if r.random() < 0.2:
        a = str(int(a) * int(b) + r.choice([0, 0, 1, -1]))
    a, b = r.choice(["", "-"]) + point(a), r.choice(["", "-"]) + point(b)
    prog = r.choice(
        [
            ".a * .b",
            "[.a // .b, .a % .b]",
            "[.a + .b, .a - .b, .a < .b]",
            "div(.a, .b, 30)",
            ".a / .b",
            "(.a * .b) / .b",
            "round(.a, 7)",
            "hex(abs(int(round(.a, 0))))",
            "int(hex(abs(int(round(.b, 0)))))",
            "(.a * .b) // .b == .a // 1",
            "count by .a * 10",
        ]
    )
    return [prog], f'{{"a":{a},"b":{b}}}\n'.encode(), None


def gen_hang(r):
    """Patterns that go over the same text again and again, on longer text: the run that remembers."""
    p = pattern(r, 2)
    for _ in range(r.randint(1, 2)):
        p = r.choice(["(%s)+", "(?:%s)*", "(?:%s|a)+", "(?:a*%s)+", "(%s){1,12}"]) % p
    p += r.choice(["", "$", "x", "b$", "\\Z"])
    lines = [
        json.dumps(
            "".join(r.choice("aaab \u00e9") for _ in range(r.randint(5, 24))) + r.choice(["", "x", "!"]),
            ensure_ascii=False,
        )
        for _ in range(3)
    ]
    return ["--", f"test(., {json.dumps(p, ensure_ascii=False)})"], "\n".join(lines).encode(), None


LOOP_ATOMS = [
    r"a",
    r"b",
    r"",
    r"^",
    r"$",
    r"\b",
    r"(?=a)",
    r"(?!b)",
    r"\1",
    r"\2",
    r"(?(1)a|b)",
    r"(?(2)b|a)",
    r"(?(1)|a)",
    r"(?(1)a)",
    r"a*",
    r"b*?",
    r"a?",
    r"a??",
    r"(?<=a)",
    r"(?:)",
    r".",
]
LOOP_COUNTS = [
    "",
    "",
    *[
        "*",
        "+",
        "?",
        "*?",
        "+?",
        "??",
        "{0,2}",
        "{2}",
        "{0,2}?",
        "{1,2}",
        "{1,2}?",
        "{0,3}?",
        "{2,3}?",
        "{1,3}",
        "{2,}?",
        "{2,}",
        "*+",
        "++",
        "?+",
        "{0,2}+",
        "{1,3}+",
    ],
]


def loop(r, depth):
    parts = []
    for _ in range(r.randint(1, 3)):
        p = r.choice(LOOP_ATOMS)
        if depth > 0 and r.random() > 0.45:
            p = r.choice(["(%s)", "(%s)", "(?:%s)", "(?>%s)", "(?=%s)", "(?!%s)", "(?<=%s)"]) % loop(r, depth - 1)
        parts.append(f"(?:{p}){r.choice(LOOP_COUNTS)}")
    return "".join(parts) + ("|" + loop(r, depth - 1) if r.random() < 0.25 else "")


def gen_loops(r):
    """Loops over things that can match nothing, next to what depends on which groups took part."""
    first = r.choice(["", "a*", "a*?", "b?", "(?!)*", "a|", "|a", "(?=a)", "(?:)"])
    p = f"({first}){r.choice(LOOP_COUNTS)}({r.choice(['', 'b?', 'a|', 'a*?'])}){r.choice(LOOP_COUNTS)}"
    p += loop(r, r.randint(0, 2)) + r.choice(["", "(?(1)a|b)", "(?(2)b|a)", "\\1a", "(?(1)|b)$"])
    lines = [json.dumps("".join(r.choice("aab") for _ in range(r.randint(0, 5)))) for _ in range(6)]
    return ["--", f"test(., {json.dumps(p)})"], "\n".join(lines).encode(), None


def nest(r, depth):
    """Alternatives that overlap, in nested groups and loops of every sort, over the letters a, b and c."""
    alts = []
    for _ in range(r.randint(1, 3)):
        parts = []
        for _ in range(r.randint(0, 3)):
            p = r.choice(
                [
                    "a",
                    "b",
                    "c",
                    "ab",
                    "ba",
                    "[ab]",
                    ".",
                    "",
                    "(?<=a)",
                    "(?<=a{2})",
                    "(?<!(?:ab|ba){2})",
                    "(?=b)",
                    "(?!c)",
                    "\\1",
                    "\\2",
                ]
            )
            if depth > 0 and r.random() < 0.6:
                p = r.choice(["(%s)", "(?:%s)", "(?:%s)", "(?>%s)", "(?=%s)", "(?!%s)"]) % nest(r, depth - 1)
            n = r.randint(0, 3)
            count = r.choice(["*", "+", "?", f"{{{n}}}", f"{{{n},}}", f"{{{n},{n + r.randint(0, 2)}}}"])
            parts.append(f"(?:{p})" + r.choice(["", count, count + "?", count + "+", count + "+"]))
        alts.append("".join(parts))
    return "|".join(alts)


def gen_nest(r):
    if r.random() < 0.5:  # a loop whose rounds can't be taken back, or that is left for good
        words = "|".join(
            r.choice(["a", "b", "ab", "ba", "a?", "b*", "aab", "", "(?:a|ab)"]) for _ in range(r.randint(2, 3))
        )
        n = r.randint(0, 3)
        count = r.choice([f"{{{n}}}", f"{{{n},}}", f"{{{n},{n + r.randint(0, 3)}}}"])
        ends = ["", "a", "b", "a?", "(?<=b)", "ab", "c", "$"]
        p = r.choice(["^(?:%s)%s+%s", "^(?>(?:%s)%s%s)", "^(?>(?:%s)%s?%s)"]) % (words, count, r.choice(ends))
        lines = [json.dumps("".join(r.choice("aabc") for _ in range(r.randint(0, 7)))) for _ in range(40)]
        return ["--", f"test(., {json.dumps(p + r.choice(ends))})"], "\n".join(lines).encode(), None
    p = r.choice(["%s", "^(?:%s)$", "^(?:%s)c", "(%s)\\1", "^(?>%s)a", "(?:%s)b$"]) % nest(r, r.randint(1, 3))
    lines = [json.dumps("".join(r.choice("aabc") for _ in range(r.randint(0, 9)))) for _ in range(12)]
    return ["--", f"test(., {json.dumps(p)})"], "\n".join(lines).encode(), None


CASED = [c for c in range(0x80, 0x1F000) if chr(c).lower() != chr(c) or chr(c).upper() != chr(c)]
LONGER = [c for c in range(0x80, 0x1F000) if len(chr(c).upper()) > 1]


def gen_sets(r):
    """Sets and classes over all of Unicode, with and without case."""

    def one():
        return r.choice(
            [
                r.choice(CASED),
                r.choice(LONGER),
                r.randrange(0x21, 0x7F),
                r.randrange(0xA0, 0xD800),
                r.randrange(0xE000, 0x10000),
                r.randrange(0x10000, 0x110000),
            ]
        )

    def lit(c):
        return ("\\" if c < 0x80 and not chr(c).isalnum() else "") + chr(c)

    parts, near = [], []
    for _ in range(r.randint(1, 4)):
        a, b = sorted([one(), one()])
        if r.random() < 0.4:
            b = min(a + r.randint(0, 40), 0xD7FF if a < 0xD800 else 0x10FFFF)
        parts.append(r.choice([lit(a), f"{lit(a)}-{lit(b)}", f"{lit(a)}-{lit(b)}", "\\w", "\\D", "\\s"]))
        near += [a - 1, a, a + 1, b - 1, b, b + 1]
    p = r.choice(["", "(?i)", "(?i)", "(?ai)"]) + r.choice(["[%s]", "[^%s]"]) % "".join(parts)
    chars = [chr(c) for c in near + [one() for _ in range(20)] if 0x1F < c < 0xD800 or 0xDFFF < c < 0x110000]
    lines = [json.dumps(x, ensure_ascii=False) for c in chars for x in {c, c.lower(), c.upper(), c.upper()[0]}]
    return ["--", f"test(., {json.dumps(p, ensure_ascii=False)})"], "\n".join(lines).encode(), None


def gen_objects(r):
    """Objects with many keys, in any order and some twice."""

    def obj(n, space, deeper=True):
        one = lambda: (
            obj(r.randint(0, 20), 25, False)
            if deeper and r.random() < 0.1
            else r.choice(["1", "1.0", "2", '"x"', "null", "[1]"])
        )
        return "{" + ",".join(f'"k{r.randrange(space)}":{one()}' for _ in range(n)) + "}"

    lines = []
    for _ in range(3):
        o = obj(r.choice([0, 1, 5, 12, 13, 14, 30, 60]), r.choice([5, 15, 40, 100]))
        pairs = list(json.loads(o).items())
        r.shuffle(pairs)
        lines += [o, f'{{"a":{o},"b":{json.dumps(dict(pairs))}}}']
    prog = r.choice(
        [
            ".",
            ". == .",
            "keys(.)",
            ".k7",
            "[.k1, .k20, length(.)]",
            "count by .",
            ".a == .b",
            "[.a] == [.b]",
            "count by .a",
            'has(., "k3")',
            "expand(keys(.)) |> count by .",
        ]
    )
    return [prog], "\n".join(lines).encode(), None


def gen_grow(r):
    """Accumulators that get long: the Blood version keeps those on its heap from one record to the next."""
    step, init = r.choice(
        [
            ("[$acc, .]", "null"),
            ("[., $acc]", "[]"),
            ("[$acc, .s, .n]", '"s"'),
            ("$acc + str(.n)", '""'),
            ("$acc + .s", '"é"'),
            ("upper($acc + .s)", '"x"'),
            ("{a: $acc, b: .n}", "{}"),
            ("[$acc[1], .s + .s, [$acc]]", "null"),
            ("{k: [$acc], n: .n * .n}", "0"),
            ("if .n % 7 == 0 then null else [$acc, .s, .n]", "null"),
            ("if .n < 5 then .s else [$acc, [.n, [.s]]]", "0"),
            ("$acc * 1000000007 + .n", "12345678901234567890123"),
        ]
    )
    fold = r.choice(["acc", "acc", "scan"])
    n = r.choice([5, 40, 300, 900]) if fold == "acc" else r.choice([5, 40, 150])
    lines = []
    for _ in range(n):
        key = r.choice(["1", "1.0", '"1"', "null", "[1,2]", '"é"', str(r.randrange(30))])
        text = json.dumps(r.choice("abcé😀") * r.choice([0, 1, 3, 50, 200]), ensure_ascii=r.random() < 0.5)
        lines.append(f'{{"n":{r.randrange(10 ** r.randint(1, 40))},"s":{text},"k":{key}}}')
    if r.random() < 0.1:
        lines.insert(r.randrange(n), r.choice(['{"n":', "5", '{"n":1,"s":2,"k":3}']))
    before = ""
    if r.random() < 0.35:
        k = r.choice([1, 7, 50])
        lines = ["[" + ",".join(lines[i : i + k]) + "]" for i in range(0, n, k)]
        before = "expand(.) |> "
    before += r.choice(["", "", "", "filter(.n % 2 == 0) |> ", "take(100) |> "])
    by = r.choice(["", " by .k", " by .n % 3", " by [.k, .n % 2]"])
    after = r.choice(
        [
            "",
            "",
            " |> map(type(.))",
            " |> count",
            " |> expand([., 1, .])",
            " |> expand([., .]) |> acc [$acc, .] with 0",
            " |> take(3)",
            " |> scan [$acc, type(.)] with null by type(.) |> count",
        ]
    )
    return [f"{before}{fold} {step} with {init}{by}{after}"], "\n".join(lines).encode(), None


def gen_dates(r):
    """Dates, right and almost right, at every edge of every field, with zones and fractions, and back again."""
    two = lambda top: r.choice(
        [0, 1, 2, 3, 9, 10, 12, 23, 24, 28, 29, 30, 31, 59, 60, 61, 99, r.randint(0, top), r.randint(0, top)]
    )

    def one():
        y = r.choice(
            [0, 1, 4, 100, 400, 1600, 1899, 1900, 1969, 1970, 2000, 2023, 2024, 2100, 9999, r.randint(1, 9999)]
        )
        near = r.random() < 0.7  # mostly dates that exist
        mo, d = (r.randint(1, 12), r.choice([1, 2, 28, 28, 29, 30, 31])) if near else (two(13), two(32))
        s = f"{y:04}-{mo:02}-{d:02}"
        if r.random() < 0.9:
            h, mi, sec = (
                (r.choice([0, 23, r.randint(0, 23)]), r.choice([0, 59, r.randint(0, 59)]), r.choice([0, 59, 7]))
                if near
                else (two(24), two(60), two(60))
            )
            s += r.choice("TTTTTt ") + f"{h:02}:{mi:02}"
            if r.random() < 0.85:
                s += f":{sec:02}"
                if r.random() < 0.4:
                    s += "." + "".join(r.choice("0059") for _ in range(r.choice([0, 1, 3, 9, 25, 40])))
            s += r.choice(["Z", "Z", "z", "", "%s%02d:%02d", "%s%02d:%02d", "%s%02d:%02d", "%s%02d%02d", "%s%02d"])
            if "%" in s:
                a, b = (r.choice([0, 1, 6, 14, 23]), r.choice([0, 30, 45, 59])) if near else (two(24), two(60))
                s = s.replace("%s", r.choice("+-+-~")).replace("%02d", f"{a:02}", 1).replace("%02d", f"{b:02}", 1)
        if r.random() < 0.15:
            i = r.randrange(len(s) + 1)
            s = (
                s[:i]
                + r.choice(["", "x", " ", "0", ":", "-", "\n", "\u0661", "\u00e9", "."])
                + s[i + r.randint(0, 1) :]
            )
        return json.dumps(s)

    if r.random() < 0.3:  # the other way, at the edges of days, years and the range
        day = r.choice(
            [0, -1, 1, 59, 60, 365, 366, 11016, 11017, -719162, -719163, 2932896, 2932897, r.randint(-719200, 2932950)]
        )
        n = str(day * 86400 + r.choice([0, 0, -1, 1, 86399, r.randint(0, 86399)])) + r.choice(
            ["", "", ".0", ".5", ".000000000000000001", ".999999999"]
        )
        return [r.choice(["todate(.)", "fromdate(todate(.)) == .", "[todate(.), .]"])], n.encode(), None
    prog = r.choice(
        ["fromdate(.)", "fromdate(.)", "todate(fromdate(.))", "fromdate(.) % 86400", "count by fromdate(.)"]
    )
    return [prog], "\n".join(one() for _ in range(r.randint(1, 3))).encode(), None


def gen_groups(r):
    """Patterns with three to twelve groups, and what looks back at them, next to ends of lines."""
    n = r.randint(3, 12)
    parts = []
    for k in range(1, n + 1):
        body = r.choice(["a", "b", "c", "", "[ab]", "\\n", "a|b", "ab?", "A", "\u00e9", "\\w"])
        parts.append(f"({body})" + r.choice(["", "", "?", "?", "*", "*?", "??", "?+"]))
        if r.random() < 0.5:
            g = r.randint(1, k)
            parts.append(
                r.choice(
                    [
                        f"\\{g}",
                        f"(?:\\{g})?",
                        f"(?({g})b|a)",
                        f"(?({g})c)",
                        f"(?({g})|c)",
                        "$",
                        "\\Z",
                        "\\b",
                        "^",
                        "\n?",
                    ]
                )
            )
    p = (
        r.choice(["", "", "(?i)", "(?m)", "(?s)", "(?ia)", "(?im)"])
        + r.choice(["", "^"])
        + "".join(parts)
        + r.choice(["", "$", "$", "\\Z", "$\n", "$b"])
    )
    letters = r.choice(["ab", "abc\n", "aAbB", "aB\n\u00e9\u00c9", "ab\n"])
    lines = [json.dumps("".join(r.choice(letters) for _ in range(r.randint(0, 7)))) for _ in range(12)]
    lines += [json.dumps(c + c.upper() + "b", ensure_ascii=False) for c in "a\u00e9k\u00df\u03c3"]
    lines += [json.dumps(r.choice(["a", "b", "ab", "aa"]) + r.choice(["\n", "\n\n", "\nb", ""])) for _ in range(4)]
    return ["--", f"test(., {json.dumps(p, ensure_ascii=False)})"], "\n".join(lines).encode(), None


def gen_args(r):
    """Command lines: options in any place, doubled, misspelt or missing what belongs to them."""
    words = cut(
        "-f~--~-~-h~--help~--version~-.~-1~--x~-x~--help ~--a-b~--1~-ff~~ ~.~count~- .~--.~-(.)~---~/nowhere/p~--é~-f."
    )
    args = [r.choice(words) for _ in range(r.randint(0, 2))] + [r.choice(words[12:] + [".", "count"] * 4)]
    return args, r.choice([b"", b"1\n2\n", b"[3]", b"x\n"]), None


def gen_edges(r):
    """Exponents and places on both sides of every limit, and zeros written in every way."""
    n = r.choice(
        [
            9_998,
            10_000,
            10_000,
            1_000_000,
            1_000_001,
            999_999,
            999_999_999,
            1_000_000_000,
            4_000_000,
            2_000_000,
            18,
            19,
            0,
            1,
            10**17,
            10**18,
            10**19,
            2**63,
            2**64,
        ]
    )
    num = lambda: (
        r.choice(["", "-"])
        + r.choice(["0", "1", "0.0", "0.000", "1.5", "10", "9", "0.01", "100", "1" * 17, "1" * 18 + ".5", "1" * 19])
        + r.choice(["e", "E", "e-", "e+"])
        + str(max(0, n + r.randint(-2, 2)))
    )
    small = lambda: r.choice(["0", "1", "-1", "0.0", "2", "0.5", "1e3", "0e5", "0e-5", "-0", "-0.0", "1e-3", "7"])
    prog = r.choice(
        [
            "length(str(.a))",
            ".a == .b",
            "length(str(.a * .b))",
            "length(str(.a + .b))",
            ".a < .b",
            "[.a // .b, .a % .b]",
            ".a * .c == .c * .a",
            "[.b, .c, .b * .c, .b - .c, -.b]",
            "length(str(round(.a, 2)))",
            "length(str(.a / .b))",
            "count by .a",
            "{k: .a}.k == .a",
            "length(str(shift(.b, 3)))",
            "length(str(abs(.a)))",
            "[.a] == [.b]",
            "length(str(int(.a)))",
            "num(str(.b)) + .c",
            "div(.a, .b, 3) == .a",
        ]
    )
    return (
        [prog],
        f'{{"a":{r.choice([num, num, small])()},"b":{r.choice([num, small, small])()},"c":{small()}}}\n'.encode(),
        None,
    )


def gen_deep(r):
    """Programs near the limit on nesting, side by side too: what was closed has to stop counting."""
    wrap = [
        ("(", ")"),
        ("[", "]"),
        ("-", ""),
        ("not ", ""),
        ("abs(", ")"),
        ("{a: ", "}"),
        ("if ", " then 1 else 2"),
        ("if true then ", " else 0"),
        ("1 + (", ")"),
        ("[0, ", "][1]"),
        (". == (", ")"),
    ]

    def tower():
        n = r.choice([1, 2, 10, 20, 30, 31, 32, 33, 60, 61, 62, 63, 64, 65, 66])
        same = r.choice(wrap) if r.random() < 0.8 else None
        pairs = [same or r.choice(wrap) for _ in range(n)]
        return "".join(a for a, _ in pairs) + r.choice(["1", ".", "true"]) + "".join(b for _, b in reversed(pairs))

    some = [tower() for _ in range(r.choice([1, 1, 2, 3, 80]))]
    if len(some) == 80:
        t = min(some, key=len)
        some = [t] * (80 if len(t) < 300 else 3)
    return (
        ["--", r.choice(["%s", "[%s]", "[%s] |> count"]) % ", ".join(some) if len(some) > 1 else some[0]],
        r.choice([b"1\n", b"true\n", b"null\n"]),
        None,
    )


def gen_twins(r):
    """Long numbers that differ in one digit or only in how they are written: in groups, in order and side by side."""
    n = r.choice([9, 10, 17, 18, 19, 20, 27, 28, 36, 37, 46, 90])
    base = str(r.randint(1, 9)) + "".join(r.choice("0123456789") for _ in range(n - 1))

    def twin():
        s = base
        if r.random() < 0.6:
            i = r.randrange(n)
            s = s[:i] + r.choice("0123456789" if i else "123456789") + s[i + 1 :]
        if r.random() < 0.4:
            i = r.choice([1, n // 2, n])
            s = (
                s[:i] + "." + (s[i:] or "0") + r.choice(["", "0", "000000000"])
                if r.random() < 0.7
                else s + r.choice([".0", ".00", "e0", "0e-1", "000e-3"])
            )
        return r.choice(["", "", "", "-"]) + s

    pool = [twin() for _ in range(r.randint(2, 5))]
    val = lambda: r.choice(["%s", "%s", "%s", "[%s]", '{"a":%s}', '"%s"']).replace("%s", r.choice(pool))
    lines = [f'{{"k":{val()},"v":{r.choice(pool)},"w":{r.choice(pool)}}}' for _ in range(r.randint(1, 14))]
    prog = r.choice(
        [
            "count by .k",
            "sum(.v) by .k",
            "min(.v) by .w",
            "max(.v)",
            "[.v == .w, .v < .w, .v >= .w, .v != .w, .k == .v]",
            "[.v - .w, .v + .w, .v * .w]",
            "[round(.v, 0), round(.w, 3), round(.v, -9), round(.v, -18)]",
            "[.v] == [.w]",
            "{a: .v} == {a: .w}",
            "count by [.v, .w]",
            "[.v // 1, .v % 1, .v % 1000000007]",
            "scan {n: $acc.n + 1, m: .v} with {n: 0} by .k",
            "str(.v) == str(.w)",
            "div(.v, .w, 9)",
        ]
    )
    return ["--", prog], "\n".join(lines).encode(), None


UNITS = cut(
    "\\ud800~\\udbff~\\udc00~\\udfff~\\ud83d~\\ude00~\\ud7ff~\\ue000~\\uFFFF~\\u0000~\\u00e9~\\u~\\u12~"
    '\\uD83D\\uDE00~\\\\~\\/~a~n~\\n~\\q~\\b~\\f~\\r~\\t~\\"~é~😀'
)


def gen_bytes(r):
    """Text in pieces: halves of surrogate pairs, and bytes on both sides of every rule of UTF-8."""
    if r.random() < 0.5:
        data = "".join(r.choice(UNITS) for _ in range(r.randint(1, 5))).encode()
    else:
        lead = [0x7E, 0xC1, 0xC2, 0xDF, 0xE0, 0xE1, 0xEC, 0xED, 0xEE, 0xEF, 0xF0, 0xF1, 0xF3, 0xF4, 0xF5]
        rest = [0x80, 0x8F, 0x90, 0x9F, 0xA0, 0xBF, 0x80, 0xBF, 0x80, 0xBF, 0x7E, 0xC2]
        data = b"".join(
            bytes([r.choice(lead)] + [r.choice(rest) for _ in range(r.choice([0, 1, 2, 2, 3, 3]))])
            for _ in range(r.choice([1, 1, 2]))
        )
    data = r.choice([b"", b"x", "\u00e9".encode()]) + data + r.choice([b"", b"", b"x"])
    line = b'"' + data + r.choice([b'"', b'"', b'"', b'"', b""])
    line = r.choice([line, line, b"[" + line + b"]", b"{" + line + b":1}", b'{"a":' + line + b"}"])
    prog = r.choice([".", ".", "length(.)", "[., .]", "str(.)", "count by .", "upper(str(.))", 'split(str(.), "x")'])
    return [prog], line + r.choice([b"", b"\n", b"\n7\n"]), None


ESCAPES = cut(
    "\\~\\x~\\x4~\\x41~\\x411~\\u~\\u004~\\u0041~\\u00410~\\U~\\U0000004~\\U00000041~\\U000000412~"
    "\\U0010ffff~\\U00110000~\\N~\\N{~\\N{DIGIT ONE}~\\0~\\01~\\012~\\0123~\\1~\\11~\\111~\\377~\\400~\\8~"
    "\\18~\\181~\\118~\\17~\\07~\\178~\\a~\\e~\\v~\\_~\\-~\\ ~\\]"
)
OPENERS = cut(
    "(~(?~(?:~(?P~(?P<~(?P<a~(?P<a>~(?P<1>~(?P=a)~(?P=a~(?P=b)~(?(~(?(1~(?(1)~(?(a)~(?(2)~(?(0)~(?(-1)~(?<~"
    "(?<a~(?<=~(?<!~(?>~(?#~(?#a)~(?i~(?i)~(?i:~(?-i:~(?i-~(?a-u:~(?au)~(?L)~(?x:~(?-~(?ii:~(?i-i:~(?z)~(?=~"
    "(?!~(?\\<a)~(?\\:a)~(?<\\=a)~(?P\\=a)~(?x)~(?-i~(?a-i"
)
OTHERS = cut(
    "a~b~)~)~)~|~[~]~[]~[^~[^]~[a-~[b-a]~[a-\\w]~[\\w-a]~-~^~$~*~+~?~{~}~{1~{1,~{1}~{,2}~{2,1}~{1,2}~{}~{x}~"
    "{1,x}~{99999}~{4294967294}~{4294967295}~{0,4294967296}~#a\n~\\s~\\S~\\W~\\D~(?<=a{2})~(?<!(?:ab){1})~(?<=a{1,2})~(?u:\\w(?a:\\w))~(?a:\\w(?u:\\w))~**~*?~*+~??~.~#~ ~\n~[[~[a&&b]~é"
)


def gen_escapes(r):
    """Patterns that are wrong, or nearly: the words of the error and its place have to be right too."""
    pick = lambda: r.choice(r.choice([ESCAPES, OPENERS, OTHERS, OTHERS]))
    p = "".join(pick() for _ in range(r.randint(1, 5)))
    if r.random() < 0.3:
        p = "[" + "".join(r.choice(ESCAPES + ["a", "-", "]", "^", "\\w"]) for _ in range(r.randint(1, 3))) + "]"
    if r.random() < 0.1:  # with blanks and comments that don't count
        p = r.choice(["(?x)", "(?x)", "(?x: ", "(?x)(?-x: "]) + "".join(
            r.choice(
                [
                    "a",
                    "b",
                    " ",
                    "\n",
                    "\t",
                    "#a\n",
                    "# b)",
                    "\\#",
                    "\\ ",
                    "[ #]",
                    "|",
                    "(",
                    ")",
                    "+",
                    " *",
                    "(?-x:a b)",
                    "(?x: a )",
                ]
            )
            for _ in range(r.randint(1, 7))
        )
    if r.random() < 0.15:  # a group looked back at from within itself
        p = r.choice(
            [
                "(%s\\1)",
                "(a)(%s\\2%s)",
                "(?P<a>%s(?P=a))",
                "(%s(?(1)a|b))",
                "((%s)\\1)",
                "(?<=(a)\\1)%s",
                "(?<=(%s\\1))",
            ]
        ).replace("%s", pick())
    if p.count("(") > p.count(")") and r.random() < 0.7:
        p += ")" * (p.count("(") - p.count(")"))
    if r.random() < 0.05:  # side by side, what was closed has to stop counting
        p = r.choice(["(?:a)", "(?=a)", "(a)", "(?i:a)", "[a]", "a{1}", "(?:a|b)?", "(?>a*)"]) * r.choice(
            [40, 90, 99, 100, 101, 250, 1100]
        ) + r.choice(["", p])
    lines = [
        json.dumps(t)
        for t in [
            "",
            "a" * 1100,
            "a",
            "A",
            "b",
            "aa",
            "ab",
            "1",
            "\n",
            "a\n",
            "\u00e9",
            "\t",
            "9",
            "-",
            "]",
            "I1",
            "{}",
            "a{}",
            "a{x}",
            "{",
            "}",
            "7",
            "\x07",
            "\x0f7",
            "a\u00e9",
            "\u00e9a",
            "\u00e9\u00e9",
        ]
    ]
    return ["--", f"test(., {json.dumps(p, ensure_ascii=False)})"], "\n".join(lines).encode(), None


def gen_hex(r):
    """Hex both ways at every length, and counts of places written as 2.000 or 20e-1."""
    n = r.choice([1, 2, 7, 8, 13, 14, 15, 16, 17, 27, 28, 29, 63, 64, 65, 300, 447, 448, 449, 1000])
    h = r.choice(["f" * n, "1" + "0" * (n - 1), "".join(r.choice("0123456789abcdefABCDEF") for _ in range(n))])
    if r.random() < 0.15:
        i = r.randrange(n)
        h = h[:i] + r.choice(["g", "_", " ", "-", "0x", "\u0661"]) + h[i + 1 :]
    k = r.choice([0, 1, 2, 9, 18, 40, -1, -3, -9, 1000, 10000, 10001])
    w = r.choice(["%d", "%d.0", "%d.000000000", "%d." + "0" * 20, "%de0", "%d0e-1", "%d.5", "%d." + "0" * 30 + "1"]) % k
    prog = r.choice(
        [
            'int("0x" + .h)',
            'hex(int("0x" + .h))',
            "int(.h)",
            "hex(.n)",
            'hex(int("0x" + .h) + 1)',
            'int("-0x" + .h)',
            "round(.n, .k)",
            "shift(.n, .k)",
            "div(.n, 7, .k)",
            "length(str(shift(.n, .k)))",
            "take(3) |> .k",
        ]
    )
    num = r.choice(
        [
            str(int("".join(c for c in h if c in "0123456789abcdefABCDEF") or "0", 16)),
            str(r.randrange(10 ** r.randint(1, 30))),
            "0.125",
            "-2.50",
        ]
    )
    return ["--", prog], f'{{"h":{json.dumps(h)},"n":{num},"k":{w}}}'.encode(), None


def inside(r, depth):
    """Lookarounds and atomic groups in one another, with loops that always move on and no back-references."""
    alts = []
    for _ in range(r.choice([1, 1, 2, 2, 3])):
        p = ""
        for _ in range(r.randint(1, 4)):
            if depth and r.random() < 0.5:
                q = r.choice(["(?=%s)", "(?!%s)", "(?>%s)", "(?>%s)", "(?:%s)", "(?:%s)"]) % inside(r, depth - 1)
                p += q + (r.choice(["", "*", "+", "*?", "+?", "{1,3}", "*+", "++", "{2,}"]) if q[2] == ":" else "")
            else:
                p += r.choice(["a", "b", "a", "b", ".", "[ab]", "ab", "ba", "c"])
                p += r.choice(["", "", "", "*", "+", "?", "*?", "+?", "??", "*+", "++", "{1,2}", "{2}", "{0,2}?"])
        alts.append(p)
    return "|".join(alts)


def gen_memo(r):
    """Any pattern after one that takes so many steps that the rest goes through the run that remembers."""
    p = r.choice(
        [
            lambda: pattern(r, 2),
            lambda: nest(r, r.randint(1, 3)),
            lambda: inside(r, r.randint(1, 3)),
            lambda: inside(r, r.randint(1, 3)),
            lambda: f"(?:(?={inside(r, 2)})[ab])*",
            lambda: loop(r, 2),
            lambda: loop(r, 2) + r.choice(["(?:a?)*+", "(?:|a)++", "(?>b?)", "a*+", ""]),
            lambda: f"(?:{nest(r, 2)})" + r.choice(["+", "*", "{1,3}", "*+"]),
        ]
    )()
    if r.random() < 0.4:  # looked at, or entered for good, again and again from one place after the other
        x = r.choice(["a*b", "a+?[bc]", "(?:a|aa)*b", ".*c", "(?:ab?)*", "a*(?:b|c)", "(?:a|b)*?c", "a{1,3}b?"])
        y = (
            r.choice(
                [
                    "(?:(?=%s)a)*",
                    "(?:(?=%s).)*?",
                    "(?:(?!%s).|b)*",
                    "(?:a(?>%s)?)*",
                    "(?:(?>%s)|a)*?",
                    "(?:(?=(?>%s)c).|a)*",
                    "(?>(?:(?=%s)a|b)*)",
                ]
            )
            % x
        )
        p = y + r.choice(["", "b", "c", "[abc]*", "b$", p])
    ends = ["%s", "(?:%s)$", "(?>%s)", "(?>%s)+b", "(?:b|(?>%s)c)*$", "(?>(?>%s)*?c)*$"]
    p = "^(?:(?:a+)+!|" + r.choice(["a*", "a*", ".*?", "a{13}"]) + r.choice(ends).replace("%s", p) + ")"
    lines = [
        json.dumps("a" * r.choice([13, 14, 16]) + "".join(r.choice("aabc\n") for _ in range(r.randint(0, 9))))
        for _ in range(3)
    ]
    return ["--", f"test(., {json.dumps(p, ensure_ascii=False)})"], "\n".join(lines).encode(), None


def gen_ties(r):
    """Halves, and what is just under or over one, at every length: round() and div() go to the even neighbour."""
    k = r.choice([0, 1, 2, 3, 8, 9, 10, 17, 18, 19, 27, 40])
    n = r.choice([0, 1, 2, 3, 8, 9, 10, 17, 18, 19, 30])
    head = str(r.randrange(10**n)) if n else ""
    tail = r.choice(
        ["5", "5", "5", "50", "500000000000", "5" + "0" * 20 + "1", "4" + "9" * r.choice([1, 9, 20]), "49", "51"]
    )
    whole, _, frac = (
        head.rjust(k + 1, "0")[: -k or None] + "." + (head.rjust(k + 1, "0")[-k:] if k else "")
    ).partition(".")
    x = r.choice(["", "-"]) + str(int(whole)) + "." + frac + tail
    m = r.choice([2, 4, 5, 8, 16, 25, 40, 2**20, 5**9, 2**40, 10**9, 10**18, 2 * 10**18, 5**30])
    a = str(r.choice([1, 3, 5, 7, 9, 11, r.randrange(1, 10**6, 2), r.randrange(1, 10**20, 2)])) + r.choice(
        ["", "", ".5", ".25"]
    )
    prog = r.choice(
        [
            "round(.x, .k)",
            "[round(.x, .k), round(-.x, .k)]",
            "div(.a, .m, .k)",
            "[div(.a, .m, .j), div(-.a, .m, .j), div(.a, -.m, .j)]",
            "round(.x * 10, .k - 1)",
            "round(.a / .m, .j)",
            "[.a // .m, .a % .m, -.a // .m, -.a % .m]",
            ".a / .m",
            "round(shift(.x, .k), 0)",
            "round(.a * 5, -1)",
            "div(.x, 1, .k)",
        ]
    )
    return (
        ["--", prog],
        f'{{"x":{x},"k":{k},"a":{a},"m":{m},"j":{r.choice([0, 1, 2, 3, 5, 9, 18, 30])}}}'.encode(),
        None,
    )


def gen_pairs(r):
    """Two values of the same make that differ in one place, or nowhere: compared, grouped and taken apart."""

    def value(d):
        k = r.random()
        if d == 0 or k < 0.3:
            return r.choice(
                ["1", "1.0", "2", "-0", "0", "10e-1", '"a"', '"1"', '"\\u0061"', "null", "true", "false", "[]", "{}"]
            )
        if k < 0.65:
            return [value(d - 1) for _ in range(r.randint(0, 5))]
        return [(f'"{c}"', value(d - 1)) for c in r.sample(["a", "b", "c", "k1", "k10", "\u00e9", ""], r.randint(0, 5))]

    def near(v):
        if not isinstance(v, list) or not v or r.random() < 0.1:
            return {"1": "1.00", "2": "3", "[]": "{}", "true": "1"}.get(v, v) if isinstance(v, str) else value(1)
        i = r.randrange(len(v))
        out = list(v)
        out[i] = (v[i][0], near(v[i][1])) if isinstance(v[i], tuple) else near(v[i])
        if isinstance(v[0], tuple):
            r.shuffle(out)
        elif r.random() < 0.2:
            out.insert(i, out.pop())
        return out[:-1] if r.random() < 0.05 else out

    def text(v):
        if isinstance(v, str):
            return v
        if v and isinstance(v[0], tuple):
            return "{" + ",".join(f"{k}:{text(x)}" for k, x in v) + "}"
        return "[" + ",".join(map(text, v)) + "]"

    lines = []
    for _ in range(4):
        v = value(3)
        w = near(v) if r.random() < 0.7 else v
        lines += [f'{{"a":{text(x)},"b":{text(y)}}}' for x, y in ((v, w), (w, v))]
    prog = r.choice(
        [
            ".a == .b",
            ".a != .b",
            "[.a, 1] == [.b, 1]",
            "{x: .a, y: 2} == {y: 2, x: .b}",
            "count by .a",
            "expand([.a, .b]) |> count by .",
            "sum(1) by [.b, .a]",
            'if type(.a) == "object" then keys(.a) else length(str(.b))',
            'expand(if type(.a) == "array" then .a else [.b, .a]) |> [., .]',
            "scan [$acc == .a, .b] with null by .b",
            "[.a.a, .a.k1, .b.c, .b[0], .a[-1], .a[1]]",
            "[.a.a ?? .b.b ?? 0, .b[1] ?? .a]",
        ]
    )
    return [prog], "\n".join(lines).encode(), None


def gen_types(r):
    """Every builtin and operator on every type of value, in every place: the errors have to be the same too."""
    kinds = [
        "null",
        "true",
        "1",
        "1.5",
        "-3",
        "0",
        '"a"',
        '"12"',
        '"0x1f"',
        '""',
        "[1, 2]",
        "[]",
        '{"a": 1}',
        "{}",
        ".",
        ".a",
        ".b",
        "2.0",
    ]
    arg = lambda: r.choice(kinds)
    one = cut("int~num~str~hex~abs~length~keys~type~lower~upper~fromdate~todate")
    two = cut("round~shift~has~split~join~startswith~endswith")
    call = lambda: r.choice(
        [
            f"{r.choice(one)}({arg()})",
            f"{r.choice(two)}({arg()}, {arg()})",
            f"{r.choice(two)}({arg()}, {arg()})",
            f"div({arg()}, {arg()}, {arg()})",
            f"test({arg()}, " + r.choice(['"a")', '"(")', f"{arg()})"]),
            f"{arg()} {r.choice(['+', '-', '*', '/', '//', '%', '==', '!=', '<', '<=', '>', '>=', 'and', 'or', '??'])} {arg()}",
            f"{r.choice(['-', 'not '])}{arg()}",
            f"if {arg()} then {arg()} else {arg()}",
            f"({arg()})[{arg()}]",
            f"({arg()}).a",
            f"{r.choice(one + two)}({', '.join(arg() for _ in range(r.randint(0, 4)))})",
        ]
    )
    prog = r.choice(
        [
            "%s",
            "%s",
            "%s",
            "sum(%s)",
            "max(%s)",
            "min(%s) by .a",
            "filter(%s)",
            "expand(%s)",
            "take(%s)",
            "str(%s)",
            "count by %s",
        ]
    )
    data = "\n".join(
        r.choice(['{"a": 2, "b": "x"}', '{"a": [1], "b": 0.5}', "null", "7", '"a"', "[3, 4]", '{"a": null}'])
        for _ in range(r.randint(1, 3))
    )
    return ["--", prog.replace("%s", call())], data.encode(), None


KINDS = {
    "fuzz": gen_fuzz,
    "arith": gen_arith,
    "fold": gen_fold,
    "json": gen_json,
    "soup": gen_soup,
    "regex": gen_regex,
    "text": gen_text,
    "objects": gen_objects,
    "long": gen_long,
    "hang": gen_hang,
    "loops": gen_loops,
    "nest": gen_nest,
    "sets": gen_sets,
    "grow": gen_grow,
    "dates": gen_dates,
    "groups": gen_groups,
    "args": gen_args,
    "edges": gen_edges,
    "deep": gen_deep,
    "twins": gen_twins,
    "bytes": gen_bytes,
    "escapes": gen_escapes,
    "hex": gen_hex,
    "memo": gen_memo,
    "ties": gen_ties,
    "pairs": gen_pairs,
    "types": gen_types,
}


class TooSlow(BaseException):
    """Not an Exception: jelq.py catches OSError, which TimeoutError is."""


def too_slow(*_):
    raise TooSlow


def work(job):
    signal.signal(signal.SIGALRM, too_slow)
    seed, kinds, n = job
    r = random.Random(seed)
    tally, bad = {}, []
    for _ in range(n):
        kind = r.choice(kinds)
        args, data, _ = KINDS[kind](r)
        if any("\0" in a for a in args):
            continue
        try:
            args[-1].encode("utf-8")
        except UnicodeEncodeError:
            continue
        signal.alarm(1 if kind in ("hang", "loops", "nest", "memo", "groups", "escapes") else 60)
        try:
            a = reference(args, data)
        except TooSlow:
            tally[kind, "python too slow", "error"] = tally.get((kind, "python too slow", "error"), 0) + 1
            continue
        finally:
            signal.alarm(0)
        try:
            b = blood(args, data)
        except subprocess.TimeoutExpired:
            b = (b"", b"timeout", None)
        v = verdict(a, b, args, data)
        ran = "ran" if a[2] == 0 else "error"
        tally[kind, v, ran] = tally.get((kind, v, ran), 0) + 1
        if v == "DIFFERENT":
            bad.append((kind, args, data, a, b))
    return tally, bad


def main():
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 20000
    seed = int(sys.argv[4]) if len(sys.argv) > 4 else 1
    jobs = int(sys.argv[5]) if len(sys.argv) > 5 else os.cpu_count()
    kinds = os.environ.get("KINDS", ",".join(k for k in KINDS if k not in ("long", "hang", "memo"))).split(",")
    size = 250
    total, bad = {}, []
    with multiprocessing.Pool(jobs) as pool:
        for tally, worse in pool.imap_unordered(
            work, [(seed * 1_000_003 + i, kinds, size) for i in range(max(1, n // size))]
        ):
            for k, c in tally.items():
                total[k] = total.get(k, 0) + c
            bad += worse
    for kind in kinds:
        row = {
            v: sum(c for (k, w, _), c in total.items() if k == kind and w == v) for v in ("same", "known", "DIFFERENT")
        }
        ran = sum(c for (k, _, s), c in total.items() if k == kind and s == "ran")
        print(
            f"{kind:6} {sum(row.values()):8} cases ({ran} ran clean): {row['same']} same, {row['known']} known differences, {row['DIFFERENT']} DIFFERENT"
            + "".join(
                f", {c} where Python took over a second"
                for (k, w, _), c in total.items()
                if k == kind and w == "python too slow"
            )
        )
    for kind, args, data, a, b in bad[: int(os.environ.get("SHOW", "10"))]:
        print(
            f"\n[{kind}] {args!r}\n  input  {data[:600]!r}\n  python {a[2]} {a[0][:300]!r} {a[1][:300]!r}\n  blood  {b[2]} {b[0][:300]!r} {b[1][:300]!r}"
        )
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
