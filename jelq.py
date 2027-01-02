#!/usr/bin/env python3
"""Jelq reference interpreter.

Jelq is a deliberately small pipeline language over NDJSON streams with two
hard invariants:

  1. Exact numbers. The only number type is the exact decimal: every JSON
     number (42, 19.99, 1e18) is held exactly as written. No operator or
     builtin can produce a float or round implicitly: / is exact or an error
     (1/3 has no exact decimal), and rounding happens only via round()/div().
     There is no digit cap: numbers are libmpdec decimals (base 10^19), so
     text <-> number conversion is linear, unlike CPython's int whose
     conversion is superlinear and capped at 4300 digits by default.
  2. Streaming. Every stage is a lazy stream transformer. The language has no
     construct that buffers the stream; retained state is limited to the
     current record plus explicit accumulator state.

See SPEC.md for the grammar and semantics.
"""

from __future__ import annotations

import calendar
import datetime
import decimal
import io
import json
import os
import re
import select
import sys
import warnings
from collections.abc import Callable, Iterable, Iterator
from decimal import Decimal
from functools import lru_cache
from typing import Any, NamedTuple

Value = Any  # None | bool | Decimal (finite, never negative zero) | str | list[Value] | dict[str, Value]
Expr = Callable[[Value, Value], Value]  # (input, $acc) -> value
Stage = Callable[[Iterator[Value]], Iterator[Value]]


__version__ = "0.3.1"


class JelqError(Exception):
    """Any Jelq parse or runtime error. Errors are fatal; nothing is skipped.

    Parse errors carry the program text and the offset of the offending token,
    so the CLI can point at it.
    """

    def __init__(self, msg: str, src: str | None = None, pos: int | None = None) -> None:
        super().__init__(msg)
        self.src, self.pos = src, pos

    def pointer(self) -> str:
        """The offending program line with a caret under the error, or ''."""
        if self.src is None or self.pos is None:
            return ""
        start = self.src.rfind("\n", 0, self.pos) + 1
        end = self.src.find("\n", self.pos)
        line = self.src[start : end if end != -1 else len(self.src)]
        return f"  {line}\n  {' ' * (self.pos - start)}^"


def _where(src: str, pos: int) -> str:
    if "\n" not in src:
        return f"column {pos + 1}"
    return f"line {src.count(chr(10), 0, pos) + 1}, column {pos - src.rfind(chr(10), 0, pos)}"


# --------------------------------------------------------------------------
# Numbers
#
# A Jelq number is a finite Decimal, never negative zero. Integers parsed from
# plain digits have exponent 0; decimals keep their scale (0.10 stays 0.10). Every
# arithmetic step goes through _C, an unbounded-precision context that traps
# Inexact and Rounded, so a rounding bug raises instead of corrupting data.
# Never use bare Decimal operators (+, *, abs, //, %) on values: they use the
# thread's default context (28 digits) and would round silently.
# --------------------------------------------------------------------------

_C = decimal.Context(
    prec=decimal.MAX_PREC,
    Emax=decimal.MAX_EMAX,
    Emin=decimal.MIN_EMIN,
    traps=[
        decimal.Inexact,
        decimal.Rounded,
        decimal.InvalidOperation,
        decimal.DivisionByZero,
        decimal.Overflow,
        decimal.FloatOperation,
    ],
)
_ZERO = Decimal(0)
_ONE = Decimal(1)
_SMALL_HEX = 512  # hex digits converted directly; ~617 decimal digits, far below CPython's cap

# Exponent notation is compression: "1e999999999" is 11 bytes but adding 1 to it
# needs a billion digits. Numbers written in exponent form may not exceed this
# magnitude. Plainly written numbers have no limit (their cost is their length).
MAX_EXPONENT = 10_000

# Expression nesting limit. Real programs stay under ~10 levels; deeper input would
# otherwise exhaust Python's recursion limit (about 120 nested parentheses).
MAX_NESTING = 64

# Each stage is a generator that pulls from the one before it, on the C stack. Tens of thousands overflow it.
MAX_STAGES = 5_000


def _norm(d: Decimal) -> Decimal:
    return d.copy_abs() if not d else d  # erase -0, keep scale (-0.00 -> 0.00)


def _fmt(d: Decimal) -> str:
    """Plain decimal text, never exponent form (str() alone would give 1E+3)."""
    s = str(d)  # fast path: plain for ordinary numbers
    return format(d, "f") if "E" in s else s


def _parse_number(text: str) -> Decimal:
    """Exact decimal from JSON-number text, with the exponent-notation guard."""
    try:
        d = Decimal(text)  # the constructor is exact (no context rounding)
    except decimal.InvalidOperation:  # an exponent of 19 digits or more: beyond what a Decimal can hold
        d = None
    if d is None or (("e" in text or "E" in text) and abs(d.adjusted()) > MAX_EXPONENT):
        raise JelqError(f"number {text[:40]} exceeds the exponent-notation limit of 1e±{MAX_EXPONENT}")
    return _norm(d)


def _integral(d: Decimal) -> bool:
    return d == _C.to_integral_value(d)


def from_int(n: int) -> Decimal:
    """Host int -> Jelq integer, subquadratic (Decimal(int) is quadratic)."""
    if n < 0:
        return _norm(_C.minus(from_int(-n)))
    return _hex_to_dec(format(n, "x"))


@lru_cache(maxsize=256)
def _pow16(k: int) -> Decimal:
    return _C.power(Decimal(16), k)


def _hex_to_dec(h: str) -> Decimal:
    """Hex digits -> integer by divide and conquer over libmpdec multiplication."""
    if len(h) <= _SMALL_HEX:
        return Decimal(int(h, 16))
    k = len(h) // 2
    return _C.add(_C.multiply(_hex_to_dec(h[:-k]), _pow16(k)), _hex_to_dec(h[-k:]))


def _dec_to_hex(n: Decimal, width: int = 0) -> str:
    """Non-negative integer -> hex digits (zero-padded to width), divide and conquer."""
    if n < _pow16(_SMALL_HEX):
        return format(int(n), "x").zfill(width)
    hex_len = (n.adjusted() + 1) * 5 // 6 + 1  # 1 decimal digit ~ 0.83 hex digits
    k = hex_len // 2
    q, r = _C.divmod(n, _pow16(k))
    low = _dec_to_hex(r, k)
    return (low.lstrip("0") or "0" if not q else _dec_to_hex(q) + low).zfill(width)


# --------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------


def typeof(v: Value) -> str:
    if v is None:
        return "null"
    if v is True or v is False:
        return "boolean"
    t = type(v)
    if t is Decimal:
        return "number"
    if t is str:
        return "string"
    if t is list:
        return "array"
    if t is dict:
        return "object"
    raise JelqError(f"not a Jelq value: {t.__name__}")


def from_host(v: Any) -> Value:
    """Convert a host value for the Python API: int -> Jelq integer; floats rejected."""
    t = type(v)
    if t is int:
        return from_int(v)
    if t is Decimal:
        if not v.is_finite():
            raise JelqError(f"not a finite number: {v}")
        return _norm(v)
    if t is list:
        return [from_host(x) for x in v]
    if t is dict:
        if any(type(k) is not str for k in v):
            raise JelqError("object keys must be strings")
        return {k: from_host(x) for k, x in v.items()}
    typeof(v)  # accepts null/bool/str, raises for anything else (e.g. float)
    return v


def equal(a: Value, b: Value) -> bool:
    ta, tb = typeof(a), typeof(b)
    if ta != tb:
        return False
    if ta == "array":
        return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
    if ta == "object":
        return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
    return a == b


_encode_basestring = json.encoder.encode_basestring  # C implementation; = json.dumps(s, ensure_ascii=False)
_SURROGATE = re.compile("[\ud800-\udfff]")


def _encode_str(s: str) -> str:
    """JSON string text. Lone surrogates (valid JSON "\\ud800", not encodable as UTF-8) stay escaped."""
    t = _encode_basestring(s)
    if not t.isascii() and _SURROGATE.search(t):  # isascii() is a fast C check
        t = _SURROGATE.sub(lambda m: f"\\u{ord(m.group()):04x}", t)
    return t


_LITERALS = {None: "null", True: "true", False: "false"}


def _encode(v: Value, out: list[str], sort_keys: bool) -> None:
    t = type(v)
    if t is str:
        out.append(_encode_str(v))
    elif t is Decimal:
        # Grouping keys: numerically equal numbers (1, 1.0, 1.00) share one canonical text.
        out.append(_fmt(_C.normalize(v)) if sort_keys else _fmt(v))
    elif t is dict:
        out.append("{")
        first = True
        for k in sorted(v) if sort_keys else v:
            out.append(_encode_str(k) + ":" if first else "," + _encode_str(k) + ":")
            first = False
            _encode(v[k], out, sort_keys)
        out.append("}")
    elif t is list:
        out.append("[")
        for i, x in enumerate(v):
            if i:
                out.append(",")
            _encode(x, out, sort_keys)
        out.append("]")
    elif v is None or t is bool:
        out.append(_LITERALS[v])
    else:
        typeof(v)  # raises


def _canon(v: Value) -> str:
    """Canonical text of a value, for grouping keys (equal() <=> same text)."""
    out: list[str] = []
    _encode(v, out, sort_keys=True)
    return "".join(out)


# --------------------------------------------------------------------------
# Input / output
# --------------------------------------------------------------------------


def _reject_constant(text: str) -> Value:
    raise JelqError(f"{text} in input (Jelq numbers are exact decimals; NaN/Infinity have no value)")


_DECODER = json.JSONDecoder(parse_int=_parse_number, parse_float=_parse_number, parse_constant=_reject_constant)


def decode_record(text: str) -> Value:
    try:
        return _DECODER.decode(text)
    except JelqError:
        raise
    except RecursionError:
        raise JelqError("input nested too deeply") from None
    except ValueError as e:  # JSONDecodeError
        raise JelqError(f"invalid input: {e}") from None


def encode_record(v: Value) -> str:
    out: list[str] = []
    try:
        _encode(v, out, sort_keys=False)
    except RecursionError:
        raise JelqError("output nested too deeply") from None
    return "".join(out)


# --------------------------------------------------------------------------
# Lexer
# --------------------------------------------------------------------------


class Tok(NamedTuple):
    kind: str  # num | str | var | ident | op | eof
    text: str
    pos: int


_TOKEN = re.compile(
    r"""
     (?P<ws>\s+|\#[^\n]*)
    |(?P<num>[0-9][0-9_]*(?:\.[0-9][0-9_]*)?(?:[eE][+-]?[0-9]+)?)
    |(?P<str>"(?:[^"\\\n]|\\.)*")
    |(?P<var>\$[A-Za-z_][A-Za-z0-9_]*)
    |(?P<ident>[A-Za-z_][A-Za-z0-9_]*)
    |(?P<op>\|>|\?\?|==|!=|<=|>=|//|[-+*/%<>.,:()\[\]{}])
    """,
    re.VERBOSE,
)
_NUM_LITERAL = re.compile(r"(0|[1-9][0-9]*(_[0-9]+)*)(\.[0-9]+(_[0-9]+)*)?([eE][+-]?[0-9]+)?")


def tokenize(src: str) -> list[Tok]:
    toks: list[Tok] = []
    i = 0
    while i < len(src):
        m = _TOKEN.match(src, i)
        if not m:
            raise JelqError(f"parse error at {_where(src, i)}: unexpected {src[i]!r}", src, i)
        kind = m.lastgroup
        assert kind is not None
        if kind != "ws":
            if kind == "num" and not _NUM_LITERAL.fullmatch(m.group()):
                raise JelqError(f"parse error at {_where(src, i)}: bad number literal {m.group()!r}", src, i)
            toks.append(Tok(kind, m.group(), i))
        i = m.end()
    toks.append(Tok("eof", "", len(src)))
    return toks


# --------------------------------------------------------------------------
# Operators and builtins
# --------------------------------------------------------------------------


def _need(v: Value, t: str, what: str) -> Value:
    if typeof(v) != t:
        raise JelqError(f"{what} expects {t}, got {typeof(v)}")
    return v


def _bool(v: Value, what: str) -> bool:
    return _need(v, "boolean", what)


def _add(a: Value, b: Value) -> Value:
    ta, tb = typeof(a), typeof(b)
    if ta == tb == "number":
        return _norm(_C.add(a, b))
    if ta == tb == "string":
        return a + b
    raise JelqError(f"cannot add {ta} and {tb}")


def _num_op(name: str, fn: Callable[[Decimal, Decimal], Decimal]) -> Callable[[Value, Value], Value]:
    def op(a: Value, b: Value) -> Value:
        return _norm(fn(_need(a, "number", f"'{name}'"), _need(b, "number", f"'{name}'")))

    return op


def _need_int(v: Value, what: str) -> Decimal:
    d = _need(v, "number", what)
    if not _integral(d):
        raise JelqError(f"{what} expects an integer, got {_short(d)}")
    return _norm(_C.to_integral_value(d))  # exact here; quantize would signal Rounded on 2.0


def _short(d: Decimal) -> str:
    s = _fmt(d)
    return s if len(s) <= 40 else f"{s[:18]}...{s[-18:]} ({len(s.lstrip('-'))} digits)"


def _floor_divmod(a: Decimal, b: Decimal) -> tuple[Decimal, Decimal]:
    """Floor division: a = b*q + r, with r taking the sign of b (Python semantics)."""
    if not b:
        raise JelqError("division by zero")
    q, r = _C.divmod(a, b)  # truncates toward zero
    if r and (r < 0) != (b < 0):
        q, r = _C.subtract(q, _ONE), _C.add(r, b)
    return _norm(q), _norm(r)


def _exact_div(a: Decimal, b: Decimal) -> Decimal:
    """a / b exactly, or an error if the quotient has no finite decimal expansion.

    If a/b terminates, its coefficient has at most digits(A) + k digits, where
    10^k clears the 2s and 5s of b's reduced denominator and k <= log2(B) <
    4*digits(B). So computing at that precision with Inexact trapped is exact
    whenever an exact answer exists, and signals Inexact exactly when none does.
    """
    if not b:
        raise JelqError("division by zero")
    ctx = decimal.Context(
        prec=len(_fmt(a)) + 4 * len(_fmt(b)) + 2,
        Emax=decimal.MAX_EMAX,
        Emin=decimal.MIN_EMIN,
        traps=[decimal.Inexact, decimal.InvalidOperation, decimal.DivisionByZero, decimal.Overflow],
    )
    try:
        return ctx.divide(a, b)
    except decimal.Inexact:
        raise JelqError(
            f"{_short(a)} / {_short(b)} has no exact decimal result "
            "(round explicitly with div(a, b, places), or use // for floor division)"
        ) from None


_HALF_EVEN = decimal.Context(
    prec=decimal.MAX_PREC,
    Emax=decimal.MAX_EMAX,
    Emin=decimal.MIN_EMIN,
    rounding=decimal.ROUND_HALF_EVEN,
    traps=[decimal.InvalidOperation, decimal.Overflow],
)


def _places(n: Value, what: str) -> int:
    k = _need_int(n, what)
    if abs(k) > MAX_EXPONENT:
        raise JelqError(f"{what}: places must be within ±{MAX_EXPONENT}")
    return int(k)


def _b_round(x: Value, n: Value) -> Decimal:
    """Explicit rounding to n decimal places, half to even (banker's rounding)."""
    d, k = _need(x, "number", "round()"), _places(n, "round()")
    return _norm(_HALF_EVEN.quantize(d, Decimal(1).scaleb(-k)))


def _b_div(a: Value, b: Value, n: Value) -> Decimal:
    """a / b rounded to n decimal places, half to even, with no double rounding."""
    x, y, k = _need(a, "number", "div()"), _need(b, "number", "div()"), _places(n, "div()")
    if not y:
        raise JelqError("division by zero")
    q, r = _C.divmod(_C.scaleb(x, k), y)  # q truncated toward zero; r exact
    twice_r, abs_y = _C.multiply(Decimal(2), _C.abs(r)), _C.abs(y)
    if twice_r > abs_y or (twice_r == abs_y and _C.remainder(q, Decimal(2))):
        q = _C.add(q, -_ONE if (x < 0) != (y < 0) else _ONE)
    return _norm(_C.scaleb(q, -k))  # q is an integer, so this is exact


_ARITH: dict[str, Callable[[Value, Value], Value]] = {
    "+": _add,
    "-": _num_op("-", _C.subtract),
    "*": _num_op("*", _C.multiply),
    "/": _num_op("/", _exact_div),
    "//": _num_op("//", lambda a, b: _floor_divmod(a, b)[0]),
    "%": _num_op("%", lambda a, b: _floor_divmod(a, b)[1]),
}


def _orderable(a: Value, b: Value) -> None:
    ta, tb = typeof(a), typeof(b)
    if ta != tb or ta not in ("number", "string"):
        raise JelqError(f"cannot order {ta} and {tb}")


def _less(a: Value, b: Value) -> bool:
    _orderable(a, b)
    return a < b


def _ordered(fn: Callable[[Value, Value], bool]) -> Callable[[Value, Value], bool]:
    def op(a: Value, b: Value) -> bool:
        _orderable(a, b)
        return fn(a, b)

    return op


_COMPARE: dict[str, Callable[[Value, Value], bool]] = {
    "==": equal,
    "!=": lambda a, b: not equal(a, b),
    "<": _less,
    ">": _ordered(lambda a, b: a > b),
    "<=": _ordered(lambda a, b: a <= b),
    ">=": _ordered(lambda a, b: a >= b),
}

_INT_TEXT = re.compile(r"-?(0|[1-9][0-9]*)|0x[0-9a-fA-F]+")
_NUM_TEXT = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?|0x[0-9a-fA-F]+")


def _b_int(v: Value) -> Decimal:
    t = typeof(v)
    if t == "number":
        return _need_int(v, "int()")
    if t == "string" and _INT_TEXT.fullmatch(v):
        return _hex_to_dec(v[2:]) if v.startswith("0x") else _norm(Decimal(v))
    raise JelqError(f"int() cannot convert {t} {encode_record(v)[:40]} (num() accepts decimals)")


def _b_num(v: Value) -> Decimal:
    t = typeof(v)
    if t == "number":
        return v
    if t == "string" and _NUM_TEXT.fullmatch(v):
        return _hex_to_dec(v[2:]) if v.startswith("0x") else _parse_number(v)
    raise JelqError(f"num() cannot convert {t} {encode_record(v)[:40]}")


def _b_str(v: Value) -> str:
    t = typeof(v)
    if t == "string":
        return v
    if t == "number":
        return _fmt(v)
    raise JelqError(f"str() expects number or string, got {t}")


def _b_hex(v: Value) -> str:
    n = _need_int(v, "hex()")
    if n < 0:
        raise JelqError("hex() expects a non-negative integer")
    return "0x" + _dec_to_hex(n)


def _b_length(v: Value) -> Decimal:
    t = typeof(v)
    if t in ("string", "array", "object"):
        return Decimal(len(v))
    raise JelqError(f"length() expects string, array or object, got {t}")


def _b_has(o: Value, k: Value) -> bool:
    return _need(k, "string", "has()") in _need(o, "object", "has()")


_BUILTINS: dict[str, tuple[int, Callable[..., Value]]] = {
    "int": (1, _b_int),
    "num": (1, _b_num),
    "round": (2, _b_round),
    "shift": (2, lambda x, n: _norm(_C.scaleb(_need(x, "number", "shift()"), _places(n, "shift()")))),
    "div": (3, _b_div),
    "str": (1, _b_str),
    "hex": (1, _b_hex),
    "abs": (1, lambda v: _C.abs(_need(v, "number", "abs()"))),
    "length": (1, _b_length),
    "keys": (1, lambda v: list(_need(v, "object", "keys()"))),
    "has": (2, _b_has),
    "type": (1, typeof),
    "test": (2, lambda s, pat: None),  # parsed specially in Parser.call: the pattern must be a literal
    "split": (2, lambda s, sep: _b_split(s, sep)),
    "join": (2, lambda a, sep: _b_join(a, sep)),
    "startswith": (2, lambda s, x: _need(s, "string", "startswith()").startswith(_need(x, "string", "startswith()"))),
    "endswith": (2, lambda s, x: _need(s, "string", "endswith()").endswith(_need(x, "string", "endswith()"))),
    "lower": (1, lambda s: _need(s, "string", "lower()").lower()),
    "upper": (1, lambda s: _need(s, "string", "upper()").upper()),
    "fromdate": (1, lambda s: _b_fromdate(s)),
    "todate": (1, lambda x: _b_todate(x)),
}


# -- strings


def _compile_regex(pattern: str) -> re.Pattern[str]:
    """Compile a test() pattern. Called at parse time only: patterns are literals in the program."""
    try:
        with warnings.catch_warnings():  # with -W error, a doubtful pattern would end in a traceback
            warnings.simplefilter("ignore")
            return re.compile(pattern)
    except (re.error, OverflowError, RecursionError, ValueError) as e:
        raise JelqError(f"invalid regex {pattern[:40]!r}: {e}") from None


def _b_split(s: Value, sep: Value) -> list[str]:
    text, sep_text = _need(s, "string", "split()"), _need(sep, "string", "split()")
    if not sep_text:
        raise JelqError("split() separator must not be empty")
    return text.split(sep_text)


def _b_join(a: Value, sep: Value) -> str:
    items, sep_text = _need(a, "array", "join()"), _need(sep, "string", "join()")
    for x in items:
        if typeof(x) != "string":
            raise JelqError(f"join() expects an array of strings, found {typeof(x)} (convert with str())")
    return sep_text.join(items)


# -- dates. Exact: fractional seconds stay exact decimals. A time without a
# timezone is ambiguous, so it is an error rather than a guess.

_ISO_DATE = re.compile(  # [0-9], not \d: \d also matches non-ASCII digits such as Arabic-Indic
    r"(?P<y>[0-9]{4})-(?P<mo>[0-9]{2})-(?P<d>[0-9]{2})"
    r"(?:[Tt ](?P<h>[0-9]{2}):(?P<mi>[0-9]{2})(?::(?P<s>[0-9]{2})(?P<f>\.[0-9]+)?)?"
    r"(?P<tz>[Zz]|[+-][0-9]{2}:[0-9]{2}))?"
)
_FIRST_SECOND = -62135596800  # 0001-01-01T00:00:00Z
_LAST_SECOND = 253402300799  # 9999-12-31T23:59:59Z
_EPOCH = datetime.datetime(1970, 1, 1, tzinfo=datetime.UTC)


def _b_fromdate(v: Value) -> Decimal:
    """ISO 8601 date or date-time with timezone -> exact seconds since 1970-01-01T00:00:00Z."""
    s = _need(v, "string", "fromdate()")
    m = _ISO_DATE.fullmatch(s)
    if not m:
        hint = (
            " (add a timezone such as Z)"
            if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt ][0-9]{2}:[0-9]{2}.*", s)
            else ""
        )
        raise JelqError(f"fromdate() cannot parse {s[:40]!r}{hint}")
    g = m.groupdict()
    try:
        dt = datetime.datetime(
            int(g["y"]), int(g["mo"]), int(g["d"]), int(g["h"] or 0), int(g["mi"] or 0), int(g["s"] or 0)
        )
    except ValueError as e:
        raise JelqError(f"fromdate() invalid date {s[:40]!r}: {e}") from None
    seconds = calendar.timegm(dt.timetuple())
    tz = g["tz"]
    if tz and tz not in ("Z", "z"):
        hours, minutes = int(tz[1:3]), int(tz[4:6])
        if hours > 23 or minutes > 59:
            raise JelqError(f"fromdate() invalid timezone offset {tz!r} in {s[:40]!r}")
        sign = 1 if tz[0] == "+" else -1
        seconds -= sign * (hours * 3600 + minutes * 60)
    result = Decimal(seconds)
    if g["f"]:
        result = _C.add(result, Decimal("0" + g["f"]))
    return _norm(result)


def _b_todate(v: Value) -> str:
    """Exact seconds since the epoch -> ISO 8601 UTC text, keeping any fraction exactly."""
    x = _need(v, "number", "todate()")
    # Range check before int(): int() of a million-digit number is quadratic.
    if not _FIRST_SECOND <= x < _LAST_SECOND + 1:
        raise JelqError(f"todate() out of range (years 0001-9999): {_short(x)}")
    whole = _floor_divmod(x, _ONE)[0]
    frac = _C.subtract(x, whole)
    dt = _EPOCH + datetime.timedelta(seconds=int(whole))
    frac_text = _fmt(frac)[1:] if frac else ""  # "0.250" -> ".250"
    # Explicit fields: strftime("%Y") gives "286", not ISO "0286", for years < 1000 on glibc.
    return f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}{frac_text}Z"


def _index(base: Value, key: Value) -> Value:
    tb, tk = typeof(base), typeof(key)
    if tb == "null":
        return None
    if tb == "object" and tk == "string":
        return base.get(key)
    if tb == "array" and tk == "number":
        if not _integral(key):
            raise JelqError(f"array index must be an integer, got {_short(key)}")
        n = len(base)
        if not -n <= key < n:  # compare before int(): key may have millions of digits
            return None
        i = int(key)
        return base[i + n if i < 0 else i]
    raise JelqError(f"cannot index {tb} with {tk}")


# --------------------------------------------------------------------------
# Parser: source -> closures. Expressions are Expr; stages are Stage.
# --------------------------------------------------------------------------

_HARD_KEYWORDS = {"with", "by", "if", "then", "else", "and", "or", "not", "true", "false", "null"}


class Parser:
    def __init__(self, src: str) -> None:
        self.src = src
        self.depth = 0
        self.toks = tokenize(src)
        self.i = 0
        self.acc_scope = False  # True only while parsing an acc/scan step

    # -- token helpers
    def peek(self, k: int = 0) -> Tok:
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self) -> Tok:
        t = self.peek()
        self.i += 1
        return t

    def is_(self, text: str, k: int = 0) -> bool:
        t = self.peek(k)
        return t.kind in ("op", "ident") and t.text == text

    def accept(self, text: str) -> bool:
        if self.is_(text):
            self.i += 1
            return True
        return False

    def expect(self, text: str) -> None:
        if not self.accept(text):
            self.fail(f"expected {text!r}")

    def fail(self, msg: str, tok: Tok | None = None) -> None:
        t = tok or self.peek()
        found = "end of program" if t.kind == "eof" else repr(t.text)
        raise JelqError(f"parse error at {_where(self.src, t.pos)}: {msg}, found {found}", self.src, t.pos)

    # -- program
    def program(self) -> Stage:
        stages = [self.stage()]
        while self.accept("|>"):
            if len(stages) == MAX_STAGES:
                self.fail(f"program has too many stages (limit {MAX_STAGES})")
            stages.append(self.stage())
        if self.peek().kind != "eof":
            self.fail("expected '|>' or end of program")

        def run(it: Iterator[Value]) -> Iterator[Value]:
            for s in stages:
                it = s(it)
            return it

        return run

    def stage(self) -> Stage:
        t = self.peek()
        name = t.text if t.kind == "ident" else ""
        call = self.is_("(", 1)
        if name in ("filter", "map", "expand") and call:
            self.next()
            self.expect("(")
            e = self.expr()
            self.expect(")")
            return {"filter": _filter, "map": _map, "expand": _expand}[name](e)
        if name == "take" and call:
            self.next()
            self.expect("(")
            n = self.next()
            count = Decimal(n.text.replace("_", "")) if n.kind == "num" else None
            if count is None or not _integral(count) or count < 0 or abs(count.adjusted()) > MAX_EXPONENT:
                self.fail("take() expects a non-negative integer literal", n)
            self.expect(")")
            return _take(int(count))
        if name in ("acc", "scan"):
            self.next()
            self.acc_scope = True
            step = self.expr()
            self.acc_scope = False
            self.expect("with")
            init = self.expr()
            return _fold(step, init, self.by_clause(), emit_each=(name == "scan"))
        if name in ("sum", "min", "max") and call:
            self.next()
            self.expect("(")
            e = self.expr()
            self.expect(")")
            return _fold(*_SUGAR[name](e), self.by_clause(), emit_each=False)
        if name == "count":
            self.next()
            return _fold(*_SUGAR["count"](None), self.by_clause(), emit_each=False)
        return _map(self.expr())

    def by_clause(self) -> Expr | None:
        return self.expr() if self.accept("by") else None

    # -- expressions, lowest precedence first
    def nest(self) -> None:
        self.depth += 1
        if self.depth > MAX_NESTING:
            self.fail(f"program nested too deeply (limit {MAX_NESTING} levels)")

    def expr(self) -> Expr:
        self.nest()
        try:
            return self._expr()
        finally:
            self.depth -= 1

    def _expr(self) -> Expr:
        left = self.or_()
        while self.accept("??"):
            right = self.or_()
            left = _coalesce(left, right)
        return left

    def or_(self) -> Expr:
        left = self.and_()
        while self.accept("or"):
            right = self.and_()
            left = _or(left, right)
        return left

    def and_(self) -> Expr:
        left = self.not_()
        while self.accept("and"):
            right = self.not_()
            left = _and(left, right)
        return left

    def not_(self) -> Expr:
        if self.accept("not"):
            self.nest()
            x = self.not_()
            self.depth -= 1
            return lambda v, a: not _bool(x(v, a), "'not'")
        return self.compare()

    def compare(self) -> Expr:
        left = self.additive()
        t = self.peek()
        if t.kind == "op" and t.text in _COMPARE:
            self.next()
            right = self.additive()
            nt = self.peek()
            if nt.kind == "op" and nt.text in _COMPARE:
                self.fail("comparisons do not chain; use 'and'", nt)
            return _binary(_COMPARE[t.text], left, right)
        return left

    def additive(self) -> Expr:
        left = self.multiplicative()
        while self.peek().kind == "op" and self.peek().text in ("+", "-"):
            op = self.next().text
            left = _binary(_ARITH[op], left, self.multiplicative())
        return left

    def multiplicative(self) -> Expr:
        left = self.unary()
        while self.peek().kind == "op" and self.peek().text in ("*", "/", "//", "%"):
            op = self.next().text
            left = _binary(_ARITH[op], left, self.unary())
        return left

    def unary(self) -> Expr:
        if self.accept("-"):
            self.nest()
            x = self.unary()
            self.depth -= 1
            return lambda v, a: _norm(_C.minus(_need(x(v, a), "number", "unary '-'")))
        return self.postfix(self.primary())

    def postfix(self, base: Expr) -> Expr:
        while True:
            if self.is_(".") and self.field_follows():
                base = _index_expr(base, _const(self.field_name()))
            elif self.accept("["):
                key = self.expr()
                self.expect("]")
                base = _index_expr(base, key)
            else:
                return base

    def field_follows(self) -> bool:
        """'.' immediately followed (no space) by a name or string literal."""
        dot, nxt = self.peek(), self.peek(1)
        return nxt.kind in ("ident", "str") and nxt.pos == dot.pos + 1

    def field_name(self) -> str:
        self.next()  # '.'
        t = self.next()
        return self.string_literal(t) if t.kind == "str" else t.text

    def string_literal(self, t: Tok) -> str:
        try:
            return json.loads(t.text)
        except ValueError:
            self.fail("bad string literal", t)
            raise AssertionError  # unreachable

    def primary(self) -> Expr:
        t = self.peek()
        if t.kind == "num":
            self.next()
            return _const(_parse_number(t.text.replace("_", "")))
        if t.kind == "str":
            self.next()
            return _const(self.string_literal(t))
        if t.kind == "var":
            self.next()
            if t.text != "$acc":
                self.fail("unknown variable", t)
            if not self.acc_scope:
                self.fail("$acc is only defined in the step of acc/scan", t)
            return lambda v, a: a
        if self.is_("."):
            if self.field_follows():
                return _index_expr(lambda v, a: v, _const(self.field_name()))
            self.next()
            return lambda v, a: v
        if self.accept("("):
            e = self.expr()
            self.expect(")")
            return e
        if self.accept("["):
            items: list[Expr] = []
            if not self.accept("]"):
                items.append(self.expr())
                while self.accept(","):
                    items.append(self.expr())
                self.expect("]")
            return lambda v, a: [f(v, a) for f in items]
        if self.accept("{"):
            return self.object_literal()
        if t.kind == "ident":
            if t.text in ("true", "false", "null"):
                self.next()
                return _const({"true": True, "false": False, "null": None}[t.text])
            if t.text == "if":
                return self.conditional()
            if t.text in _BUILTINS and self.is_("(", 1):
                return self.call()
            if t.text in _HARD_KEYWORDS:
                self.fail("unexpected keyword", t)
            self.fail("unknown name (fields are written .name)", t)
        self.fail("expected an expression", t)
        raise AssertionError  # unreachable

    def object_literal(self) -> Expr:
        fields: list[tuple[str, Expr]] = []
        seen: set[str] = set()
        if not self.accept("}"):
            while True:
                kt = self.next()
                if kt.kind == "ident":
                    key = kt.text
                elif kt.kind == "str":
                    key = self.string_literal(kt)
                else:
                    self.fail("expected an object key", kt)
                if key in seen:
                    self.fail(f"duplicate key {key!r}", kt)
                seen.add(key)
                self.expect(":")
                fields.append((key, self.expr()))
                if not self.accept(","):
                    break
            self.expect("}")
        return lambda v, a: {k: f(v, a) for k, f in fields}

    def conditional(self) -> Expr:
        self.expect("if")
        c = self.expr()
        self.expect("then")
        yes = self.expr()
        self.expect("else")
        no = self.expr()
        return lambda v, a: yes(v, a) if _bool(c(v, a), "'if'") else no(v, a)

    def call(self) -> Expr:
        name = self.next()
        self.expect("(")
        if name.text == "test":  # test(s, "literal"): data must never supply a regex (ReDoS)
            subject = self.expr()
            self.expect(",")
            pt = self.next()
            if pt.kind != "str":
                self.fail("test() pattern must be a string literal", pt)
            try:
                rx = _compile_regex(self.string_literal(pt))
            except JelqError as e:
                self.fail(str(e), pt)
            self.expect(")")
            return lambda v, a: rx.search(_need(subject(v, a), "string", "test()")) is not None
        args: list[Expr] = []
        if not self.accept(")"):
            args.append(self.expr())
            while self.accept(","):
                args.append(self.expr())
            self.expect(")")
        arity, fn = _BUILTINS[name.text]
        if len(args) != arity:
            self.fail(f"{name.text}() takes {arity} argument(s), got {len(args)}", name)
        return lambda v, a: fn(*(f(v, a) for f in args))


# -- expression combinators (separate functions so closures bind correctly)


def _const(c: Value) -> Expr:
    return lambda v, a: c


def _binary(op: Callable[[Value, Value], Value], l: Expr, r: Expr) -> Expr:
    return lambda v, a: op(l(v, a), r(v, a))


def _index_expr(base: Expr, key: Expr) -> Expr:
    return lambda v, a: _index(base(v, a), key(v, a))


def _coalesce(l: Expr, r: Expr) -> Expr:
    def f(v: Value, a: Value) -> Value:
        x = l(v, a)
        return r(v, a) if x is None else x

    return f


def _or(l: Expr, r: Expr) -> Expr:
    return lambda v, a: _bool(l(v, a), "'or'") or _bool(r(v, a), "'or'")


def _and(l: Expr, r: Expr) -> Expr:
    return lambda v, a: _bool(l(v, a), "'and'") and _bool(r(v, a), "'and'")


# -- stages


def _filter(pred: Expr) -> Stage:
    def run(it: Iterator[Value]) -> Iterator[Value]:
        for v in it:
            if _bool(pred(v, None), "filter()"):
                yield v

    return run


def _map(f: Expr) -> Stage:
    def run(it: Iterator[Value]) -> Iterator[Value]:
        for v in it:
            yield f(v, None)

    return run


def _expand(f: Expr) -> Stage:
    def run(it: Iterator[Value]) -> Iterator[Value]:
        for v in it:
            yield from _need(f(v, None), "array", "expand()")

    return run


def _take(n: int) -> Stage:
    def run(it: Iterator[Value]) -> Iterator[Value]:
        if n == 0:
            return  # upstream is never pulled
        for i, v in enumerate(it, 1):
            yield v
            if i == n:
                return  # upstream is not pulled again

    return run


def _fold(step: Expr, init: Expr, key: Expr | None, emit_each: bool) -> Stage:
    """acc (emit_each=False) and scan (emit_each=True), optionally grouped."""

    def run(it: Iterator[Value]) -> Iterator[Value]:
        start = init(None, None)
        if key is None:
            acc = start
            for v in it:
                acc = step(v, acc)
                if emit_each:
                    yield acc
            if not emit_each:
                yield acc
            return
        groups: dict[str, list[Value]] = {}  # canon(key) -> [key, acc]; first-seen order
        for v in it:
            k = key(v, None)
            g = groups.setdefault(_canon(k), [k, start])
            g[1] = step(v, g[1])
            if emit_each:
                yield {"key": g[0], "value": g[1]}
        if not emit_each:
            for k, acc in groups.values():
                yield {"key": k, "value": acc}

    return run


def _orderable_value(x: Value, what: str) -> Value:
    # Checked on every value, so a null fails the same way wherever it appears in the stream.
    if typeof(x) not in ("number", "string"):
        raise JelqError(f"{what} expects numbers or strings, got {typeof(x)}")
    return x


def _sugar_min(e: Expr) -> tuple[Expr, Expr]:
    def step(v: Value, a: Value) -> Value:
        x = _orderable_value(e(v, None), "min()")
        return x if a is None or _less(x, a) else a  # a is None only before the first value

    return step, _const(None)


def _sugar_max(e: Expr) -> tuple[Expr, Expr]:
    def step(v: Value, a: Value) -> Value:
        x = _orderable_value(e(v, None), "max()")
        return x if a is None or _less(a, x) else a

    return step, _const(None)


_SUGAR: dict[str, Callable[[Any], tuple[Expr, Expr]]] = {
    "sum": lambda e: ((lambda v, a: _ARITH["+"](a, _need(e(v, None), "number", "sum()"))), _const(_ZERO)),
    "count": lambda _: ((lambda v, a: _C.add(a, _ONE)), _const(_ZERO)),
    "min": _sugar_min,
    "max": _sugar_max,
}


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def compile_program(src: str) -> Stage:
    try:
        return Parser(src).program()
    except RecursionError:  # backstop; MAX_NESTING should make this unreachable
        raise JelqError("program nested too deeply") from None


def run_values(src: str, values: Iterable[Value]) -> Iterator[Value]:
    """Run a program over host values (converted lazily; ints become Jelq integers)."""
    return compile_program(src)(from_host(v) for v in values)


def run_lines(src: str, lines: Iterable[str] | Iterable[bytes]) -> Iterator[Value]:
    """Run a program over NDJSON lines (str, or bytes decoded as strict UTF-8).

    Errors carry the input line number.
    """
    program = compile_program(src)  # parse errors surface before any input is read
    lineno = 0

    def source() -> Iterator[Value]:
        nonlocal lineno
        for line in lines:
            lineno += 1
            if isinstance(line, bytes):
                try:
                    line = line.decode("utf-8")
                except UnicodeDecodeError as e:
                    raise JelqError(f"not valid UTF-8 (byte {e.start + 1})") from None
            text = line.strip(" \t\r\n")  # JSON's own white space: a line of anything else is a bad record, not a blank
            if text:
                yield decode_record(text)

    def guarded() -> Iterator[Value]:
        try:
            yield from program(source())
        except JelqError as e:
            raise JelqError(f"input line {lineno}: {e}") from None
        except decimal.DecimalException as e:  # exactness guard: an interpreter bug, never data loss
            raise JelqError(f"input line {lineno}: internal exactness check failed: {e!r}") from None
        except RecursionError:
            raise JelqError(f"input line {lineno}: value nested too deeply") from None

    return guarded()


USAGE = f"""usage: jelq [options] PROGRAM [FILE ...]
       jelq [options] -f PROGRAM_FILE [FILE ...]

Reads NDJSON (one JSON value per line) from FILEs or stdin and writes NDJSON.
Numbers are exact decimals; nothing is ever rounded unless the program says so.

options:
  -f FILE      read the program from FILE (may span lines; # starts a comment)
  --version    print the version and exit
  -h, --help   print this help and exit
  --           end of options (programs starting with '-', like -.a, also work without it)

stages (joined with |>):
  filter(e)  map(e)  expand(e)  take(n)  e           (a bare expression is map(e))
  acc STEP with INIT [by KEY]    scan STEP with INIT [by KEY]    ($acc in STEP)
  sum(e)  count  min(e)  max(e)  [by KEY]

builtins:
  {"  ".join(f"{n}()" for n in ("int", "num", "str", "hex", "abs", "round", "div", "shift", "length", "keys", "has", "type"))}
  {"  ".join(f"{n}()" for n in ("test", "split", "join", "startswith", "endswith", "lower", "upper", "fromdate", "todate"))}

numbers: 0.1 + 0.2 = 0.3 exactly. a / b is exact or an error (1/3 has no exact
  decimal); round(x, n) and div(a, b, n) round half to even, only when called.

exit status: 0 ok, 1 runtime error (input line is reported), 2 usage or parse error
spec: SPEC.md   version: {__version__}"""


def _say(text: str) -> None:
    """A message for people. With stderr closed it goes nowhere: print() would put it among the results."""
    if sys.stderr is not None:
        print(text, file=sys.stderr)


class _Patient(io.RawIOBase):
    """A raw stream that waits when it isn't ready. If whoever started us left a pipe in non-blocking mode, Python
    takes "nothing there yet" for the end of the input, and the total would be that of the records so far."""

    def __init__(self, raw: io.RawIOBase) -> None:
        self.raw = raw

    def readable(self) -> bool:
        return self.raw.readable()

    def writable(self) -> bool:
        return self.raw.writable()

    def readinto(self, b: Any) -> int:
        while (n := self.raw.readinto(b)) is None:
            select.select([self.raw], [], [])
        return n

    def write(self, b: Any) -> int:
        while (n := self.raw.write(b)) is None:
            select.select([], [self.raw], [])
        return n


def _stdin() -> Any:
    buf = sys.stdin.buffer
    return io.BufferedReader(_Patient(buf.raw), 1 << 17) if isinstance(buf, io.BufferedReader) else buf


def _stdout() -> Any:
    """With PYTHONUNBUFFERED, sys.stdout.buffer is a raw file, whose write() may take only a part."""
    buf = sys.stdout.buffer
    raw = buf if isinstance(buf, io.RawIOBase) else getattr(buf, "raw", None)
    if raw is None or (raw is not buf and getattr(os, "get_blocking", lambda fd: True)(raw.fileno())):
        return buf
    return io.BufferedWriter(_Patient(raw))


def _parse_args(argv: list[str]) -> tuple[str, list[str]] | int:
    """(program, files), or an exit code. Unknown '-x' words are programs, not flags."""
    args = argv[1:]
    src: str | None = None
    while args:
        a = args[0]
        if a in ("-h", "--help"):
            print(USAGE)
            return 0
        if a == "--version":
            print(f"jelq {__version__}")
            return 0
        if a == "-f":
            if len(args) < 2:
                _say("jelq: -f needs a file name")
                return 2
            try:
                with open(args[1], "rb") as f:
                    src = f.read().decode("utf-8")
            except OSError as e:
                _say(f"jelq: cannot read program file: {e}")
                return 2
            except UnicodeDecodeError as e:
                _say(f"jelq: program file is not valid UTF-8 (byte {e.start + 1})")
                return 2
            args = args[2:]
            continue
        if a == "--":
            args = args[1:]
            break
        if re.fullmatch(r"--[A-Za-z][-A-Za-z]*", a):
            _say(f"jelq: unknown option {a} (see jelq --help)")
            return 2
        break
    if src is None:
        if not args:
            _say(USAGE.split("\n\n")[0])
            return 2
        try:
            # The bytes that were typed, read as UTF-8 whatever the locale made of them.
            src, args = os.fsencode(args[0]).decode("utf-8"), args[1:]
        except UnicodeDecodeError as e:
            _say(f"jelq: program is not valid UTF-8 (byte {e.start + 1})")
            return 2
    return src, args


def main(argv: list[str]) -> int:
    parsed = _parse_args(argv)
    if isinstance(parsed, int):
        return parsed
    src, paths = parsed
    try:
        compile_program(src)
    except JelqError as e:
        _say(f"jelq: {e}")
        if e.pointer():
            _say(e.pointer())
        return 2

    # Bytes in, bytes out: NDJSON is UTF-8 by definition, whatever the locale says.
    def lines() -> Iterator[bytes]:
        if not paths:
            yield from _stdin()  # each line is returned as soon as it arrives on a pipe
        for p in paths:
            with open(p, "rb") as f:
                yield from f

    if sys.stdout is None or (sys.stdin is None and not paths):
        _say("jelq: standard input or output is closed")
        return 1
    out = _stdout()
    try:
        for v in run_lines(src, lines()):
            out.write(encode_record(v).encode("utf-8") + b"\n")
            out.flush()  # progressive: each result is visible downstream immediately
    except JelqError as e:
        _say(f"jelq: {e}")
        return 1
    except BrokenPipeError:
        # Downstream closed (e.g. `| head`): not an error. Point stdout at /dev/null so the
        # interpreter's final flush cannot fail and turn the exit status into 120.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except OSError as e:
        _say(f"jelq: {e}")  # e.g. an input file that does not exist
        return 1
    except MemoryError:
        _say("jelq: out of memory (see SPEC.md §5 on resource use)")
        return 1
    return 0


def cli() -> None:
    """Console-script entry point (`jelq` after pip install)."""
    sys.exit(main(sys.argv))


if __name__ == "__main__":
    cli()
