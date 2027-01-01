#!/usr/bin/env python3
"""Writes tables.blood: the character facts jelq.py gets from Python (str.lower, str.upper, repr and
the re module), as sorted number tables. Run it with the Python that runs the reference.

Usage: python3 tools/make_tables.py > tables.blood
"""

import _sre
import re
import sys
import unicodedata
from re import _casefix

ALL = range(0x110000)
SUR = range(0xD800, 0xE000)


def ranges(pred):
    out, start = [], None
    for c in ALL:
        if pred(c):
            if start is None:
                start = c
        elif start is not None:
            out += [start, c - 1]
            start = None
    if start is not None:
        out += [start, 0x10FFFF]
    return out


def const(name, doc, xs):
    print(f"\n/// {doc}")
    print(f"pub const {name}: [u32; {len(xs)}] = [")
    for i in range(0, len(xs), 16):
        print("    " + ", ".join(map(str, xs[i : i + 16])) + ",")
    print("]")


def mapping(f):
    one, more = [], []
    for c in ALL:
        t = f(chr(c))
        if t == chr(c):
            continue
        if len(t) == 1:
            one += [c, ord(t)]
        else:
            more += [c] + [ord(x) for x in t] + [0] * (3 - len(t))
    return one, more


def final(s):
    return s.lower()[-1] == "\u03c2"


word, digit, space = (re.compile(p) for p in (r"\w", r"\d", r"\s"))
print("/// Made by tools/make_tables.py. Do not edit.")
print(f"/// Python {sys.version.split()[0]}, Unicode {unicodedata.unidata_version}.")
print("namespace jelq")
const("WORD_RANGES", r"\\w: first and last of each run.", ranges(lambda c: word.match(chr(c))))
const("DIGIT_RANGES", r"\\d: first and last of each run.", ranges(lambda c: digit.match(chr(c))))
const("SPACE_RANGES", r"\\s, which is also what strip() removes.", ranges(lambda c: space.match(chr(c))))
assert all(bool(space.match(chr(c))) == chr(c).isspace() for c in ALL)
const("PLAIN_RANGES", "What repr() writes as it is.", ranges(lambda c: chr(c).isprintable()))
const("LETTER_RANGES", "Letters, as str.isalpha() has them.", ranges(lambda c: chr(c).isalpha()))
const("NAME_START_RANGES", "What a group's name can start with.", ranges(lambda c: chr(c).isidentifier()))
const("NAME_RANGES", "What can follow in a group's name.", ranges(lambda c: ("a" + chr(c)).isidentifier()))
lo, lo3 = mapping(str.lower)
up, up3 = mapping(str.upper)
const("LOWER_ONE", "lower(): from, to.", lo)
const("LOWER_MORE", "lower(): from, then up to three characters.", lo3)
const("UPPER_ONE", "upper(): from, to.", up)
const("UPPER_MORE", "upper(): from, then up to three characters.", up3)
# A capital sigma at the end of a word has its own small letter. Found by asking, as the two properties
# behind it are not exposed.
skip = {c for c in ALL if c not in SUR and final("A" + chr(c) + "\u03a3") and not final(chr(c) + "\u03a3")}
const("SIGMA_SKIP", "Skipped when looking for a letter next to a capital sigma.", ranges(lambda c: c in skip))
const(
    "SIGMA_LETTER",
    "Counts as a letter next to a capital sigma.",
    ranges(lambda c: c not in SUR and final(chr(c) + "\u03a3")),
)
# Case-insensitive matching: the characters that the re module treats as one, smallest first.
groups = {}
for c in ALL:
    low = _sre.unicode_tolower(c)
    groups.setdefault(low, set()).add(c)
for low, others in _casefix._EXTRA_CASES.items():
    for o in others:
        merged = groups.get(low, {low}) | groups.get(o, {o})
        for m in {low, o}:
            groups[m] = merged
flat, done = [], set()
for c in ALL:
    g = groups.get(_sre.unicode_tolower(c), {c})
    if len(g) > 1:
        rest = sorted(g - {c})
        assert len(rest) <= 3, (c, g)
        flat += [c] + rest + [0] * (3 - len(rest))
const("SAME_CASE", "Each character that has others like it, then those others (0 fills the row).", flat)
const(
    "RE_LOWER",
    "The re module's own one-to-one lower case: from, to.",
    [x for c in ALL if _sre.unicode_tolower(c) != c for x in (c, _sre.unicode_tolower(c))],
)
