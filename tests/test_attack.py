"""Regression tests for findings of the attempt to break Jelq (2027-01-01).

Each test states the correct behavior; the docstring says what happened in 0.3.0.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JELQ = [sys.executable, str(ROOT / "jelq.py")]


def _cli(*args: str | bytes, stdin: bytes = b"", env: dict[str, str] | None = None) -> tuple[int, bytes, bytes]:
    p = subprocess.run(
        [*JELQ, *args], input=stdin, capture_output=True, timeout=60, env={**os.environ, **(env or {})}, check=False
    )
    return p.returncode, p.stdout, p.stderr


def _unbuffered() -> dict[str, str]:
    return {**os.environ, "PYTHONUNBUFFERED": "1"}


def test_input_that_is_not_ready_yet_is_waited_for() -> None:
    """Was: with a non-blocking pipe as input, 17 and status 0: 1234 was cut to 12 and the rest left out."""
    r, w = os.pipe()
    os.set_blocking(r, False)
    with subprocess.Popen([*JELQ, "sum(.)"], stdin=r, stdout=subprocess.PIPE) as p:
        os.close(r)
        for part in (b"", b"5\n12", b"34\n"):
            time.sleep(0.3)
            os.write(w, part)
        os.close(w)
        assert p.communicate(timeout=60)[0] == b"1239\n"
        assert p.returncode == 0


def test_every_result_is_written_to_a_pipe_that_is_not_ready() -> None:
    """Was: with a non-blocking pipe as output and PYTHONUNBUFFERED=1, records were lost, status 0."""
    for env in (_unbuffered(), {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}):
        r, w = os.pipe()
        os.set_blocking(w, False)
        with subprocess.Popen(
            [*JELQ, "expand(.) |> scan $acc + . with 0"], stdin=subprocess.PIPE, stdout=w, env=env
        ) as p:
            os.close(w)
            assert p.stdin is not None
            p.stdin.write(("[" + ",".join(["1"] * 50_000) + "]\n").encode())
            p.stdin.close()
            time.sleep(0.5)  # the pipe is full by now
            with open(r, "rb") as f:
                assert f.read() == b"".join(b"%d\n" % i for i in range(1, 50_001))
            assert p.wait(60) == 0


def test_a_cut_result_is_an_error() -> None:
    """Was: with PYTHONUNBUFFERED=1 and room for only a part of a result, that part and status 0."""
    resource = pytest.importorskip("resource")
    with tempfile.TemporaryDirectory() as d, open(Path(d) / "out", "wb") as out:
        p = subprocess.run(
            [*JELQ, "."],
            input=b'"' + b"a" * 1500 + b'"\n',
            stdout=out,
            stderr=subprocess.PIPE,
            env=_unbuffered(),
            preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (1024, 1024)),
            timeout=60,
            check=False,
        )
    assert p.returncode == 1 and b"File too large" in p.stderr


def test_program_argument_is_utf8_whatever_the_locale() -> None:
    """Was: 0 and status 0 in a Latin-1 locale, as the "é" of the program was read as two letters."""
    env = {"LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}
    data = '{"a":"é","v":5}\n'.encode()
    assert _cli('filter(.a == "é") |> sum(.v)'.encode(), stdin=data, env=env) == (0, b"5\n", b"")


def test_program_argument_that_is_not_utf8() -> None:
    """Was: false and status 0; the same byte in a program file was an error."""
    code, out, err = _cli(b'. == "\xe9"', stdin='"é"\n'.encode())
    assert (code, out) == (2, b"") and b"program is not valid UTF-8 (byte 7)" in err


def test_only_json_white_space_is_blank() -> None:
    """Was: a line of a no-break space or a form feed was skipped without a word."""
    assert _cli("sum(.)", stdin=b"1\n\n \t\r\n 2 \r\n") == (0, b"3\n", b"")
    for odd in ("\u00a0", "\f", "\v", "\u2028", "\u0085", "\x1c"):
        for line in (odd, odd + "2", "2" + odd):
            code, _, err = _cli("sum(.)", stdin=f"1\n{line}\n".encode())
            assert code == 1 and b"input line 2: invalid input" in err, (odd, line, err)


def test_exponent_too_long_for_decimal() -> None:
    """Was: a traceback (decimal.InvalidOperation) from 19 digits on."""
    for n in ("1e9999999999999999999", "1e-99999999999999999999999", "0e99999999999999999999"):
        for args, data, status in (((n,), b"", 2), ((".",), n.encode(), 1), (("num(.)",), f'"{n}"'.encode(), 1)):
            code, _, err = _cli(*args, stdin=data)
            assert code == status and b"exceeds the exponent-notation limit" in err, (args, err)


def test_closed_stderr_leaves_the_output_alone() -> None:
    """Was: the error message among the results."""
    p = subprocess.run(
        ["bash", "-c", 'echo \'"x"\' | "$0" "$1" .a 2>&-', *JELQ], capture_output=True, timeout=60, check=False
    )
    assert (p.returncode, p.stdout) == (1, b"")


def test_closed_input_or_output_is_an_error_with_a_message() -> None:
    """Was: a traceback."""
    for redirect in ("<&-", ">&-"):
        p = subprocess.run(
            ["bash", "-c", f'"$0" "$1" . {redirect}', *JELQ], capture_output=True, timeout=60, check=False
        )
        assert p.returncode == 1 and p.stderr == b"jelq: standard input or output is closed\n", p.stderr


def test_too_many_stages() -> None:
    """Was: 40,000 stages ended the process with a segmentation fault."""
    assert _cli(" |> ".join(["count"] * 500), stdin=b"1\n") == (0, b"1\n", b"")
    code, _, err = _cli(" |> ".join(["count"] * 5_001), stdin=b"1\n")
    assert code == 2 and b"too many stages (limit 5000)" in err


def test_doubtful_pattern_with_warnings_as_errors() -> None:
    """Was: a FutureWarning traceback."""
    assert _cli('test(., "[[a]")', stdin=b'"a"\n', env={"PYTHONWARNINGS": "error"}) == (0, b"true\n", b"")
