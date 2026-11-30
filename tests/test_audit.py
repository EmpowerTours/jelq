"""Regression tests for findings of the pre-release audit (2026-11-30).

Each test states the correct behavior. Before the fixes they failed with the
observed defect noted in the docstring; they must keep passing afterwards.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _cli(*args: str, stdin: bytes = b"", env: dict[str, str] | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(ROOT / "jelq.py"), *args],
        input=stdin,
        capture_output=True,
        timeout=60,
        env={**os.environ, **(env or {})},
        check=False,
    )


def _clean(p: subprocess.CompletedProcess[bytes], code: int, fragment: str) -> None:
    err = p.stderr.decode("utf-8", "replace")
    assert "Traceback" not in err, err[-400:]
    assert p.returncode == code, (p.returncode, err[-400:])
    assert fragment in err, err[-400:]


def test_f1_deep_program_nesting_is_a_clean_parse_error() -> None:
    """Was: RecursionError traceback for 3000 nested parens / unary minus."""
    _clean(_cli("(" * 3000 + "1" + ")" * 3000, stdin=b"null\n"), 2, "nested too deeply")
    _clean(_cli("-" * 3000 + "1", stdin=b"null\n"), 2, "nested too deeply")


def test_f1_deep_values_are_a_clean_runtime_error() -> None:
    """Was: RecursionError traceback when comparing/grouping a value built 3000 levels deep."""
    _clean(_cli("acc [$acc] with null |> map(. == .)", stdin=b"1\n" * 3000), 1, "nested too deeply")
    _clean(_cli("acc [$acc] with null |> count by .", stdin=b"1\n" * 3000), 1, "nested too deeply")


def test_f2_lone_surrogate_round_trips_as_an_escape() -> None:
    """Was: UnicodeEncodeError traceback. "\\ud800" is valid JSON text; keep it, escaped."""
    p = _cli(".", stdin=b'"a\\ud800b"\n')
    assert p.returncode == 0, p.stderr.decode()[-300:]
    assert p.stdout == b'"a\\ud800b"\n'


def test_f3_non_utf8_locale_does_not_crash() -> None:
    """Was: UnicodeDecodeError traceback with PYTHONIOENCODING=ascii. NDJSON is UTF-8 by definition."""
    p = _cli(".", stdin='"é"\n'.encode(), env={"PYTHONIOENCODING": "ascii"})
    assert p.returncode == 0, p.stderr.decode()[-300:]
    assert p.stdout == '"é"\n'.encode()


def test_f4_invalid_utf8_is_a_clean_error_from_file_and_stdin() -> None:
    """Was: traceback for a file; silent pass-through of broken bytes on stdin."""
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "bad.ndjson"
        f.write_bytes(b'{"a":1}\n{"a":"\xff"}\n')
        _clean(_cli(".", str(f)), 1, "not valid UTF-8")
    _clean(_cli(".", stdin=b'{"a":1}\n{"a":"\xff\xfe"}\n'), 1, "not valid UTF-8")


def test_f5_regex_pattern_must_be_a_literal() -> None:
    """Was: test(.s, .p) took the pattern from data; (a+)+$ hung the process (ReDoS)."""
    _clean(_cli("test(.s, .p)", stdin=b'{"s":"aaa!","p":"(a+)+$"}\n'), 2, "string literal")
    _clean(_cli('test(.s, "[")'), 2, "invalid regex")  # now caught before reading input
    assert _cli('test(.s, "^a+!$")', stdin=b'{"s":"aaa!"}\n').stdout == b"true\n"


def test_f6_timezone_offset_is_validated() -> None:
    """Was: +99:99 silently produced a timestamp."""
    for off in ("+99:99", "+24:00", "+05:60"):
        _clean(_cli(f'fromdate("2026-01-01T00:00:00{off}")', stdin=b"null\n"), 1, "offset")
    assert _cli('fromdate("1970-01-01T00:00:00-23:59")', stdin=b"null\n").stdout == b"86340\n"


def test_f8_python_floor_matches_ci_and_docs() -> None:
    """Python 3.10 reached end of life (Oct 2026); the floor is 3.11 everywhere."""
    assert 'requires-python = ">=3.11"' in (ROOT / "pyproject.toml").read_text()
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert '"3.10"' not in ci and '"3.11"' in ci
    assert "Python ≥ 3.11" in (ROOT / "README.md").read_text()


# Findings from the independent review, reproduced before fixing.


def test_r1_regex_literal_errors_are_clean() -> None:
    """Was: OverflowError traceback for a{99999999999}; RecursionError for 1100 nested groups."""
    _clean(_cli('test(.s, "a{99999999999}")'), 2, "invalid regex")
    _clean(_cli('test(.s, "' + "(" * 1100 + "a" + ")" * 1100 + '")'), 2, "invalid regex")


def test_r4_broken_pipe_exits_zero() -> None:
    """Was: jelq itself exited 120 when `head` closed the pipe (failing `set -o pipefail`).

    Checks jelq's own status via PIPESTATUS; `seq` upstream gets SIGPIPE (141) as with `cat`.
    """
    script = f'seq 200000 | "{sys.executable}" "{ROOT / "jelq.py"}" . | head -1 >/dev/null; echo "${{PIPESTATUS[1]}}"'
    p = subprocess.run(["bash", "-c", script], capture_output=True, timeout=60, check=False)
    assert p.stdout.strip() == b"0", (p.stdout, p.stderr[-300:])
    assert b"Traceback" not in p.stderr and b"Exception" not in p.stderr


def test_r6_todate_rejects_huge_numbers_quickly() -> None:
    """Was: 10.9 s for a 1M-digit number (int() before the range check)."""
    import time

    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "m.ndjson"
        f.write_text("9" * 1_000_000 + "\n")
        t = time.perf_counter()
        _clean(_cli("todate(.)", str(f)), 1, "out of range")
        assert time.perf_counter() - t < 5


def test_r7_fromdate_ascii_digits_and_rfc3339_case() -> None:
    """Was: Arabic-Indic digits accepted; lowercase z accepted but lowercase t rejected."""
    _clean(_cli('fromdate("٢٠٢٤-٠١-٠١")', stdin=b"null\n"), 1, "cannot parse")
    p = _cli('[fromdate("2024-01-01t00:00:00z"), fromdate("2024-01-01T00:00:00Z")]', stdin=b"null\n")
    assert p.stdout == b"[1704067200,1704067200]\n", p.stderr


def test_r8_min_max_null_fails_regardless_of_order() -> None:
    """Was: a leading null was silently skipped, a later null was an error."""
    for data in (b"null\n5\n", b"5\nnull\n", b"null\n"):
        for prog in ("min(.)", "max(.)"):
            _clean(_cli(prog, stdin=data), 1, "expects numbers or strings, got null")
    assert _cli("min(.)").stdout == b"null\n"  # empty stream still gives null
