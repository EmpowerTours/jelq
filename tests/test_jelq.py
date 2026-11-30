"""Jelq test suite: exact integers, streaming, pipeline semantics.

Runs under pytest (`pytest tests/`) or bare Python (`python3 tests/test_jelq.py`).
"""

from __future__ import annotations

import gc
import json
import subprocess
import sys
import tracemalloc
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import random
import time
from decimal import Decimal
from fractions import Fraction

from jelq import JelqError, compile_program, encode_record, run_lines, run_values


def run(src: str, *records: Any) -> list[Any]:
    """Run over NDJSON text so the real input decoder is exercised."""
    lines = [r if isinstance(r, str) else json.dumps(r) for r in records]
    return list(run_lines(src, lines))


def raises(fn: Callable[[], Any], fragment: str) -> None:
    try:
        fn()
    except JelqError as e:
        assert fragment in str(e), f"expected {fragment!r} in {str(e)!r}"
        return
    raise AssertionError(f"expected JelqError containing {fragment!r}")


# ==========================================================================
# 1. Exact integers
# ==========================================================================

P53 = 2**53  # first integer where IEEE 754 doubles start losing integers
U256_MAX = 2**256 - 1


def test_integer_above_2_53_passes_through_byte_exact() -> None:
    line = '{"id":9007199254740993}'  # 2^53 + 1; a double reads this as ...992
    out = list(run_lines("map({id: .id})", [line]))
    assert encode_record(out[0]) == line


def test_comparison_distinguishes_neighbours_a_double_cannot() -> None:
    # As doubles, 2^53+1 and 2^53 are the same number, so '>' would be false.
    assert run(f". |> map(.a > {P53})", f'{{"a":{P53 + 1}}}') == [True]
    assert run(f". |> filter(.a == {P53})", f'{{"a":{P53 + 1}}}') == []


def test_sum_beyond_64_bits_is_exact() -> None:
    big = 2**63 - 1
    lines = [f'{{"v":{big}}}'] * 1000
    assert list(run_lines("sum(.v)", lines)) == [big * 1000]


def test_uint256_arithmetic_is_exact() -> None:
    assert run(".x + 1", f'{{"x":{U256_MAX}}}') == [2**256]
    assert run(".x * .x - 1", f'{{"x":{U256_MAX}}}') == [U256_MAX * U256_MAX - 1]


def test_hex_and_decimal_strings_parse_exactly() -> None:
    hex_text = "0x" + "f" * 64
    assert run("int(.v)", {"v": hex_text}) == [U256_MAX]
    assert run("hex(int(.v))", {"v": hex_text}) == [hex_text]
    snowflake = "1234567890123456789012"
    assert run("str(int(.id) + 1)", {"id": snowflake}) == ["1234567890123456789013"]


def test_decimal_input_is_exact_as_written() -> None:
    cases = {
        '{"a":1.5}': "1.5",
        '{"a":1e3}': "1000",
        '{"a":1.0}': "1.0",
        '{"a":0.10}': "0.10",
        '{"a":1e+21}': "1000000000000000000000",
        '{"a":-0.00}': "0.00",
        '{"a":2.5E-3}': "0.0025",
    }
    for text, want in cases.items():
        assert encode_record(next(iter(run_lines(".a", [text])))) == want, text
    for text in ('{"a":NaN}', '{"a":-Infinity}'):
        raises(lambda t=text: run(".", t), "NaN/Infinity")


def test_exponent_notation_guard() -> None:
    # 12 bytes that would expand to a billion digits on the first addition.
    raises(lambda: run(".a + 1", '{"a":1e999999999}'), "exponent-notation limit")
    assert run(". - 1e10000", "1e10000") == [0]
    (v,) = run(". + 1", "1e100")
    assert encode_record(v) == "1" + "0" * 99 + "1"
    long_plain = "1" + "0" * 20_000  # plainly written: no limit
    assert encode_record(next(iter(run_lines(".", [long_plain])))) == long_plain


def test_division_never_rounds_silently() -> None:
    assert run(".a / 4", {"a": 12}) == [3]
    assert encode_record(run(".a / 4", {"a": 13})[0]) == "3.25"
    raises(lambda: run(".a / 3", {"a": 1}), "no exact decimal result")
    assert run("[.a // 4, .a % 4]", {"a": -13}) == [[-4, 3]]  # floor semantics
    raises(lambda: run(".a // 0", {"a": 1}), "division by zero")
    raises(lambda: run(".a % 0", {"a": 1}), "division by zero")


def test_booleans_are_not_integers() -> None:
    # Python treats True == 1; Jelq must not.
    assert run("[. == 1, . == true]", "true") == [[False, True]]
    raises(lambda: run(". + 1", "true"), "cannot add boolean and number")
    assert run("sum(.)", "1", "2") == [3]
    raises(lambda: run("sum(.)", "true"), "sum() expects number")


def test_no_digit_cap() -> None:
    # CPython's int refuses >4300-digit conversions by default. Jelq has no cap.
    n = "9" * 5000
    assert list(run_lines(".", [n])) == [Decimal(n)]
    assert encode_record(next(iter(run_lines(". + 1", [n])))) == "1" + "0" * 5000


def test_million_digit_integers_are_exact_and_linear_time() -> None:
    d = 1_000_000
    line = '{"a":' + "7" * d + ',"b":' + "3" * d + "}"
    t = time.perf_counter()
    (out,) = list(run_lines("map(str(.a + .b * 2 - 1))", [line]))
    elapsed = time.perf_counter() - t
    assert out == "1" + "4" * (d - 1) + "2"  # 77..7 + 66..6 - 1 = 144..42
    assert elapsed < 5, elapsed  # CPython int parse + print alone is ~1.2 s here


def _py_str(n: int) -> str:
    old = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(0)
    try:
        return str(n)
    finally:
        sys.set_int_max_str_digits(old)


def test_hex_conversion_matches_python_beyond_the_cap() -> None:
    rng = random.Random(7)
    for digits in (1, 64, 511, 512, 513, 2000, 9000):
        h = f"{rng.getrandbits(4 * digits):x}"
        (n,) = run("int(.h)", {"h": "0x" + h})
        assert str(n) == _py_str(int(h, 16))  # oracle: CPython int (cap lifted for the check)
        assert run("hex(int(.h))", {"h": "0x" + h}) == ["0x" + (h.lstrip("0") or "0")]


def test_operators_match_python_int_oracle_far_beyond_28_digits() -> None:
    # Decimal's default context keeps 28 digits; any operation that bypasses
    # the exact context would round here and fail this oracle.
    rng = random.Random(2026)
    ops = {
        "+": lambda a, b: a + b,
        "-": lambda a, b: a - b,
        "*": lambda a, b: a * b,
        "//": lambda a, b: a // b,
        "%": lambda a, b: a % b,
    }
    prog = "map([.a + .b, .a - .b, .a * .b, .a // .b, .a % .b, -.a, abs(.a), .a < .b, .a == .b])"
    for _ in range(400):
        a = rng.choice([-1, 1]) * rng.getrandbits(rng.choice([1, 8, 100, 1000]))
        b = rng.choice([-1, 1]) * (rng.getrandbits(rng.choice([1, 8, 100, 1000])) or 1)
        (got,) = list(run_lines(prog, [f'{{"a":{a},"b":{b}}}']))
        want = [f(a, b) for f in ops.values()] + [-a, abs(a), a < b, a == b]
        assert encode_record(got) == json.dumps(want, separators=(",", ":")), (a, b)
        if b and a % b == 0:
            assert run(".a / .b", {"a": a, "b": b}) == [a // b]


def test_no_negative_zero_or_exponent_notation_in_output() -> None:
    assert encode_record(run("[0 * -5, -0, -(0), 5 % 5, -5 // 10 + 1, .z]", '{"z":-0}')[0]) == "[0,0,0,0,0,0]"
    assert encode_record(run(". * 1_000", "1000000")[0]) == "1000000000"


def test_no_operator_can_produce_a_float() -> None:
    exprs = ["1 + 2", "7 // 2", "7 % 2", "8 / 2", "-3", "abs(-3)", 'int("10")', "length([1,2])"]
    for e in exprs:
        (v,) = run(f"map({e})", "null")
        assert type(v) is Decimal and v.is_finite(), (e, v)


# --------------------------------------------------------------------------
# 1b. Exact decimals (oracle: fractions.Fraction, independent of decimal)
# --------------------------------------------------------------------------


def _rand_decimal(rng: random.Random) -> str:
    digits = str(rng.getrandbits(rng.choice([1, 10, 64, 300])))
    places = rng.choice([0, 0, 1, 2, 5, 18, 40])
    text = (
        digits
        if places == 0
        else (digits.rjust(places + 1, "0")[:-places] + "." + digits.rjust(places + 1, "0")[-places:])
    )
    return ("-" if rng.random() < 0.5 else "") + text


def _terminates(q: Fraction) -> bool:
    d = q.denominator
    for p in (2, 5):
        while d % p == 0:
            d //= p
    return d == 1


def test_decimal_operators_match_fraction_oracle() -> None:
    rng = random.Random(143)
    prog = "map([.a + .b, .a - .b, .a * .b, .a // .b, .a % .b, -.a, abs(.a), .a < .b, .a == .b])"
    for _ in range(400):
        a, b = _rand_decimal(rng), _rand_decimal(rng)
        if Fraction(b) == 0:
            continue
        A, B = Fraction(a), Fraction(b)
        (got,) = list(run_lines(prog, [f'{{"a":{a},"b":{b}}}']))
        want = [A + B, A - B, A * B, Fraction(A // B), A - B * (A // B), -A, abs(A), A < B, A == B]
        assert [Fraction(str(x)) if type(x) is Decimal else x for x in got] == want, (a, b)
        if _terminates(A / B):
            (q,) = run(".a / .b", f'{{"a":{a},"b":{b}}}')
            assert Fraction(str(q)) == A / B, (a, b)
        else:
            raises(lambda a=a, b=b: run(".a / .b", f'{{"a":{a},"b":{b}}}'), "no exact decimal result")


def test_money_examples_that_floats_get_wrong() -> None:
    def one(prog: str, *recs: str) -> str:
        return encode_record(next(iter(run_lines(prog, list(recs)))))

    assert one("sum(.v)", '{"v":0.1}', '{"v":0.2}') == "0.3"
    assert one("sum(.v)", *['{"v":0.1}'] * 10) == "1.0"
    assert one(".p * .q", '{"p":19.99,"q":3}') == "59.97"
    assert one(".v * 100", '{"v":0.07}') == "7.00"
    assert one(".v + 0.01", '{"v":123456789012345678.91}') == "123456789012345678.92"
    assert (
        one("sum(.v) |> map(. / 2)", '{"v":1000000000000000001}', '{"v":1000000000000000002}')
        == "1000000000000000001.5"
    )
    assert one("num(.p) * 2", '{"p":"0.10"}') == "0.20"  # prices shipped as strings


def test_scale_is_preserved_and_equality_is_numeric() -> None:
    assert encode_record(run(".a + .b", '{"a":0.10,"b":0.20}')[0]) == "0.30"
    assert run("[1.0 == 1, 0.10 == 0.1, 1.5 > 1.49]") == [] and run("[1.0 == 1, 0.10 == 0.1, 1.5 > 1.49]", "null") == [
        [True, True, True]
    ]
    out = run("count by .k", '{"k":1}', '{"k":1.0}', '{"k":1.00}', '{"k":2}')
    assert [g["value"] for g in out] == [3, 1]
    assert encode_record(out[0]["key"]) == "1"  # first-seen spelling is kept


def test_explicit_rounding_is_half_even_and_exact() -> None:
    def one(prog: str) -> str:
        return encode_record(run(prog, "null")[0])

    assert one("round(2.345, 2)") == "2.34"  # half to even
    assert one("round(2.355, 2)") == "2.36"
    assert one("round(-2.345, 2)") == "-2.34"
    assert one("round(1234.5, -2)") == "1200"
    assert one("div(1, 3, 4)") == "0.3333"
    assert one("div(2, 3, 2)") == "0.67"
    assert one("div(-1, 8, 2)") == "-0.12"  # -0.125 -> half to even
    assert one("div(1, 8, 2)") == "0.12"
    assert one("div(10, 4, 0)") == "2"  # 2.5 -> 2
    assert one("div(-10, 4, 0)") == "-2"
    raises(lambda: run("div(1, 0, 2)", "null"), "division by zero")
    raises(lambda: run("round(1.5, 0.5)", "null"), "expects an integer")


def test_div_matches_fraction_half_even_oracle() -> None:
    rng = random.Random(5)
    for _ in range(300):
        a, b, k = _rand_decimal(rng), _rand_decimal(rng), rng.randint(0, 25)
        if Fraction(b) == 0:
            continue
        q = Fraction(a) / Fraction(b) * 10**k
        want = Fraction(round(q), 10**k)  # Python round() on Fraction is half-even, exact
        (got,) = run(f"div(.a, .b, {k})", f'{{"a":{a},"b":{b}}}')
        assert Fraction(str(got)) == want, (a, b, k)


def test_shift_moves_the_decimal_point_exactly() -> None:
    assert encode_record(run("shift(., -18)", "1234567890123456789012")[0]) == "1234.567890123456789012"
    assert encode_record(run("shift(., 6)", "1.5")[0]) == "1500000"
    big = "115792089237316195423570985008687907853269984665640564039457584007913129639935"
    assert run("shift(shift(., -18), 18) == .", big) == [True]
    raises(lambda: run("shift(1, 1.5)", "null"), "expects an integer")
    raises(lambda: run("shift(1, 10001)", "null"), "within")


def test_integer_only_builtins_reject_fractions() -> None:
    raises(lambda: run("hex(.)", "1.5"), "expects an integer")
    raises(lambda: run("int(.)", "1.5"), "expects an integer")
    assert run("int(.)", "2.0") == [2]
    raises(lambda: run(".[0.5]", "[1,2]"), "array index must be an integer")
    raises(lambda: run('int("1.5")', "null"), "num() accepts decimals")
    assert run('num("-1.5e2")', "null") == [-150]


# --------------------------------------------------------------------------
# 1c. Strings and dates
# --------------------------------------------------------------------------


def test_string_functions() -> None:
    rec = '{"msg":"Transfer 0xAB failed","csv":"a,b,,c"}'
    assert run('test(.msg, "0x[0-9A-F]+")', rec) == [True]
    assert run('test(.msg, "^ok")', rec) == [False]
    assert run('split(.csv, ",")', rec) == [["a", "b", "", "c"]]
    assert run('join(split(.csv, ","), "|")', rec) == ["a|b||c"]
    assert run('[startswith(.msg, "Transfer"), endswith(.msg, "failed"), lower("AbC"), upper("ab")]', rec) == [
        [True, True, "abc", "AB"]
    ]
    raises(lambda: compile_program('test(.msg, "[")'), "invalid regex")
    raises(lambda: run('split(.csv, "")', rec), "must not be empty")
    raises(lambda: run('join([1, 2], ",")', rec), "array of strings")
    raises(lambda: run("lower(1)", rec), "lower() expects string")


def test_dates_match_datetime_oracle() -> None:
    import datetime as dt

    epoch = dt.datetime(1970, 1, 1, tzinfo=dt.UTC)
    rng = random.Random(1970)
    for _ in range(300):
        when = dt.datetime(
            rng.randint(1, 9999),
            rng.randint(1, 12),
            rng.randint(1, 28),
            rng.randint(0, 23),
            rng.randint(0, 59),
            rng.randint(0, 59),
        )
        off_min = rng.choice([0, 330, -480, 60, -30, 840])
        tz = dt.timezone(dt.timedelta(minutes=off_min))
        frac = rng.choice(["", ".5", ".123", ".000000001", ".999999999999"])
        zone = (
            "Z"
            if off_min == 0 and rng.random() < 0.5
            else f"{'+' if off_min >= 0 else '-'}{abs(off_min) // 60:02d}:{abs(off_min) % 60:02d}"
        )
        text = f"{when.year:04d}-" + when.strftime("%m-%dT%H:%M:%S") + frac + zone  # %Y is unpadded < 1000
        whole = (when.replace(tzinfo=tz) - epoch) // dt.timedelta(seconds=1)
        want = Fraction(whole) + (Fraction(frac) if frac else 0)
        (got,) = run("fromdate(.)", json.dumps(text))
        assert Fraction(str(got)) == want, text
        if zone == "Z":
            assert run("todate(fromdate(.))", json.dumps(text)) == [text]


def test_dates_fail_closed() -> None:
    raises(lambda: run('fromdate("2026-11-30T12:00:00")', "null"), "add a timezone")
    raises(lambda: run('fromdate("2026-02-30")', "null"), "invalid date")
    raises(lambda: run('fromdate("30/11/2026")', "null"), "cannot parse")
    raises(lambda: run("todate(1e15)", "null"), "out of range")
    assert run('fromdate("2026-11-30")', "null") == [1795996800]
    assert run("todate(-1.5)", "null") == ["1969-12-31T23:59:58.5Z"]
    assert run('todate(fromdate("0286-03-13T00:00:00Z"))', "null") == ["0286-03-13T00:00:00Z"]


# ==========================================================================
# 2. Streaming and progressive refinement
# ==========================================================================


class CountingSource:
    """An infinite NDJSON source that records how many lines were pulled."""

    def __init__(self) -> None:
        self.pulled = 0

    def __iter__(self) -> Iterator[str]:
        while True:
            self.pulled += 1
            yield f'{{"i":{self.pulled},"amount":{self.pulled * 10**20}}}'


def test_take_terminates_on_an_infinite_stream_and_pulls_only_what_it_needs() -> None:
    src = CountingSource()
    out = list(run_lines("filter(.i % 2 == 0) |> map(.amount) |> take(3)", src))
    assert out == [2 * 10**20, 4 * 10**20, 6 * 10**20]
    assert src.pulled == 6


def test_take_zero_pulls_nothing() -> None:
    src = CountingSource()
    assert list(run_lines("take(0)", src)) == []
    assert src.pulled == 0


def test_first_result_is_produced_before_later_input_is_read() -> None:
    src = CountingSource()
    it = run_lines("filter(.i > 2) |> map(.i)", src)
    assert next(it) == 3
    assert src.pulled == 3  # nothing beyond the record that produced the output


def test_scan_emits_a_refined_result_per_record() -> None:
    src = CountingSource()
    it = run_lines("scan $acc + .amount with 0", src)
    assert [next(it) for _ in range(3)] == [10**20, 3 * 10**20, 6 * 10**20]
    assert src.pulled == 3


def test_expand_is_lazy_per_record() -> None:
    src = CountingSource()
    it = run_lines("expand([.i, .i]) |> take(3)", src)
    assert list(it) == [1, 1, 2]
    assert src.pulled == 2


def _lines(n: int) -> Iterator[str]:
    for i in range(n):
        yield f'{{"id":"{i}","amount":{10**30 + i},"tags":["a","b","c"]}}'


def _peak_bytes(fn: Callable[[], Any]) -> int:
    gc.collect()
    tracemalloc.start()
    try:
        fn()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def _drain(it: Iterator[Any]) -> None:
    for _ in it:
        pass


def test_memory_is_flat_in_stream_length() -> None:
    prog = "filter(.amount > 1000) |> map({id: .id, v: .amount}) |> sum(.v)"
    small = _peak_bytes(lambda: _drain(run_lines(prog, _lines(5_000))))
    large = _peak_bytes(lambda: _drain(run_lines(prog, _lines(50_000))))
    # 10x the input must not cost ~10x the memory.
    assert large < small * 1.5 + 64_000, (small, large)


def test_memory_measurement_detects_buffering() -> None:
    # Negative control: the same measurement must catch an implementation that
    # materialises the stream, or the test above proves nothing.
    small = _peak_bytes(lambda: list(run_lines(".", _lines(5_000))))
    large = _peak_bytes(lambda: list(run_lines(".", _lines(50_000))))
    assert large > small * 5, (small, large)


def test_cli_emits_output_while_stdin_is_still_open() -> None:
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "jelq.py"), "filter(.v > 9007199254740992) |> map(.v)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdin and proc.stdout
        proc.stdin.write('{"v":9007199254740993}\n')
        proc.stdin.flush()
        # stdin stays open: a batch implementation would block here forever.
        line = _readline_with_timeout(proc.stdout, 10)
        assert line == "9007199254740993\n"
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        proc.kill()


def _readline_with_timeout(f: Any, seconds: float) -> str:
    import selectors

    sel = selectors.DefaultSelector()
    sel.register(f, selectors.EVENT_READ)
    if not sel.select(timeout=seconds):
        raise AssertionError("no output while input stream was open")
    return f.readline()


# ==========================================================================
# 3. Pipeline semantics
# ==========================================================================

EVENTS = [
    {"id": "a", "acct": "x", "amount": 5_000_000, "items": [1, 2]},
    {"id": "b", "acct": "y", "amount": 10},
    {"id": "c", "acct": "x", "amount": 2_000_000, "items": []},
]


def test_example_pipeline_from_the_brief() -> None:
    prog = ". |> filter(.amount > 1_000_000) |> map({id: .id, value: .amount}) |> acc $acc + .value with 0"
    assert run(prog, *EVENTS) == [7_000_000]


def test_map_builds_objects_and_missing_fields_are_null() -> None:
    assert run("{id: .id, n: .items}", *EVENTS) == [
        {"id": "a", "n": [1, 2]},
        {"id": "b", "n": None},
        {"id": "c", "n": []},
    ]
    assert run(".a.b.c", {}) == [None]
    assert run("length(.items ?? [])", *EVENTS) == [2, 0, 0]


def test_expand_flattens_one_level() -> None:
    assert run("expand(.items ?? []) |> map(. * 10)", *EVENTS) == [10, 20]
    raises(lambda: run("expand(.amount)", *EVENTS), "expand() expects array")


def test_grouped_acc_keeps_first_seen_key_order() -> None:
    assert run("sum(.amount) by .acct", *EVENTS) == [
        {"key": "x", "value": 7_000_000},
        {"key": "y", "value": 10},
    ]
    assert run("count by .acct", *EVENTS) == [{"key": "x", "value": 2}, {"key": "y", "value": 1}]


def test_grouping_keys_use_jelq_equality() -> None:
    # true and 1 are different keys; objects with reordered keys are one key.
    out = run("count by .k", {"k": True}, {"k": 1}, {"k": {"a": 1, "b": 2}}, {"k": {"b": 2, "a": 1}})
    assert [g["value"] for g in out] == [1, 1, 2]


def test_scan_by_emits_the_updated_group() -> None:
    assert run("scan $acc + .amount with 0 by .acct", *EVENTS) == [
        {"key": "x", "value": 5_000_000},
        {"key": "y", "value": 10},
        {"key": "x", "value": 7_000_000},
    ]


def test_min_max_and_conditionals() -> None:
    assert run("min(.amount)", *EVENTS) == [10]
    assert run("max(.amount)", *EVENTS) == [5_000_000]
    assert run('if .amount > 100 then "big" else "small"', *EVENTS) == ["big", "small", "big"]


def test_acc_can_be_followed_by_more_stages() -> None:
    assert run("sum(.amount) |> map({total: ., even: . % 2 == 0})", *EVENTS) == [{"total": 7_000_010, "even": True}]


def test_empty_stream() -> None:
    assert run("sum(.v)") == [0]
    assert run("count") == [0]
    assert run("min(.v)") == [None]
    assert run("sum(.v) by .k") == []
    assert run("filter(true)") == []


def test_blank_lines_are_skipped() -> None:
    assert list(run_lines("count", ['{"a":1}', "", "  ", '{"a":2}'])) == [2]


def test_strict_typing() -> None:
    raises(lambda: run("filter(.amount)", *EVENTS), "filter() expects boolean")
    raises(lambda: run('.amount > "1"', *EVENTS), "cannot order number and string")
    raises(lambda: run(".amount + .id", *EVENTS), "cannot add number and string")
    raises(lambda: run(".amount > .missing", *EVENTS), "cannot order number and null")
    assert run("[.id == 1, .id != 1]", *EVENTS[:1]) == [[False, True]]


def test_and_or_short_circuit() -> None:
    assert run('has(., "items") and length(.items) > 0', *EVENTS) == [True, False, False]


def test_runtime_errors_report_the_input_line() -> None:
    lines = ['{"a":1}', '{"a":2}', '{"a":"x"}']
    raises(lambda: list(run_lines("sum(.a)", lines)), "input line 3")
    raises(lambda: list(run_lines(".", ['{"a":1}', "{oops"])), "input line 2")


def test_python_api_rejects_host_floats() -> None:
    raises(lambda: list(run_values(".", [{"a": [1, 2.5]}])), "not a Jelq value")
    assert list(run_values(".a", [{"a": 2**70}])) == [2**70]


def test_parse_errors() -> None:
    cases = {
        "map($acc)": "$acc is only defined",
        "acc $acc + 1 with $acc": "$acc is only defined",
        "1 < 2 < 3": "do not chain",
        "nosuch(.a)": "unknown name",
        "length(.a, .b)": "takes 1 argument",
        "map(.a) map(.b)": "expected '|>'",
        "{a: 1, a: 2}": "duplicate key",
        "take(.n)": "integer literal",
        "007": "bad number literal",
        "1__0": "bad number literal",
        "1.": "expected '|>'",
        "take(1.5)": "non-negative integer literal",
        "filter(.a > 1": "expected ')'",
        "$x": "unknown variable",
    }
    for src, fragment in cases.items():
        raises(lambda s=src: compile_program(s), fragment)


def test_field_syntax() -> None:
    rec = {"map": 1, "weird key": 2, "a": {"b": [10, 20, 30]}}
    assert run('[.map, ."weird key", .a.b[1], .a.b[-1], .a.b[9], .["a"].b[0]]', rec) == [[1, 2, 20, 30, None, 10]]
    raises(lambda: run(".a.b.c", rec), "cannot index array with string")


def test_cli_exit_codes() -> None:
    def cli(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / "jelq.py"), *args],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    ok = cli("sum(.v)", stdin='{"v":1}\n{"v":2}\n')
    assert (ok.returncode, ok.stdout) == (0, "3\n")
    assert cli("map(").returncode == 2
    bad = cli(".", stdin='{"v":NaN}\n')
    assert bad.returncode == 1 and "NaN" in bad.stderr


def _cli(*args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "jelq.py"), *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_cli_options() -> None:
    import re

    import jelq

    # Read the version with a regex (no TOML parser needed).
    version = re.search(r'^version = "([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.MULTILINE).group(1)
    assert jelq.__version__ == version
    assert _cli("--version").stdout.strip() == f"jelq {version}"
    assert "usage: jelq" in _cli("--help").stdout and _cli("--help").returncode == 0
    # A program starting with '-' is a program, not a flag (jaq's CLI rejects this).
    assert _cli("-.a", stdin='{"a":2.5}\n').stdout == "-2.5\n"
    assert _cli("--", "-1", stdin="null\n").stdout == "-1\n"
    bad = _cli("--bogus")
    assert bad.returncode == 2 and "unknown option --bogus" in bad.stderr
    missing = _cli(".", "/nonexistent/file.ndjson")
    assert missing.returncode == 1 and "No such file" in missing.stderr


def test_cli_program_file_and_caret() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        prog = Path(d) / "p.jelq"
        prog.write_text("# total per account\nsum(.v)\n  by .k\n")
        out = _cli("-f", str(prog), stdin='{"k":"a","v":0.1}\n{"k":"a","v":0.2}\n')
        assert out.stdout == '{"key":"a","value":0.3}\n', out.stderr
        prog.write_text("filter(.a > 1)\n|> map(.a +)\n")
        err = _cli("-f", str(prog))
        assert err.returncode == 2
        assert "line 2, column 12" in err.stderr
        assert "  |> map(.a +)\n             ^" in err.stderr


def test_fuzz_smoke() -> None:
    """A short deterministic run of tests/fuzz.py; long campaigns run it directly."""
    import fuzz

    assert fuzz.main(["300", "7"]) == 0


def test_examples() -> None:
    """examples/README.md is generated from examples.json; expected values come from a Python oracle."""
    examples = json.loads((ROOT / "examples" / "examples.json").read_text())
    for ex in examples:
        out = _cli(ex["program"], str(ROOT / "examples" / ex["file"]))
        assert out.returncode == 0, (ex["title"], out.stderr)
        assert out.stdout.splitlines() == ex["expected"], ex["title"]


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"ok    {name}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL  {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
