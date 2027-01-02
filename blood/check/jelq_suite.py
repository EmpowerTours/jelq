#!/usr/bin/env python3
"""Runs Jelq's own tests (tests/test_jelq.py and tests/test_audit.py) against the Blood program, then the
streaming and memory tests that only make sense for a program of its own.

Usage: python3 check/jelq_suite.py JELQ_REPO BINARY
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

REPO, BINARY = Path(sys.argv[1]).resolve(), str(Path(sys.argv[2]).resolve())
sys.path[:0] = [str(REPO), str(REPO / "tests")]
sys.set_int_max_str_digits(0)
import test_audit
import test_jelq

import jelq

SCRIPT = str(REPO / "jelq.py")
real_run, real_popen = subprocess.run, subprocess.Popen


def swap(argv):
    """python3 jelq.py ... becomes the Blood program."""
    if argv[:2] == [sys.executable, SCRIPT]:
        return [BINARY, *argv[2:]]
    return [a.replace(f'"{sys.executable}" "{SCRIPT}"', f'"{BINARY}"') for a in argv]


class Sub:
    """subprocess as the tests see it."""

    def __getattr__(self, name):
        return getattr(subprocess, name)

    @staticmethod
    def run(argv, **k):
        if argv[2:] == ["--version"]:  # the one answer that is meant to differ
            return real_run(argv, **k)
        return real_run(swap(argv), **k)

    @staticmethod
    def Popen(argv, **k):
        return real_popen(swap(argv), **k)


def run_lines(src, lines):
    compile_program(src)
    data = b"\n".join(x if isinstance(x, bytes) else x.encode("utf-8", "surrogatepass") for x in lines)
    p = real_run([BINARY, "--", src], input=data + b"\n" if data else b"", capture_output=True, check=False)

    def results():
        for line in p.stdout.decode().splitlines():
            yield jelq.decode_record(line)
        if p.returncode:
            raise jelq.JelqError(p.stderr.decode().removeprefix("jelq: ").rstrip("\n"))

    return results()


def compile_program(src):
    p = real_run([BINARY, "--", src], input=b"", capture_output=True, check=False)
    if p.returncode == 2:
        raise jelq.JelqError(p.stderr.decode().removeprefix("jelq: "))
    return src


# These look inside the Python interpreter (how often it asks an iterator, its own allocations, its API), or
# are about Jelq's repository. The tests further down do the same job from outside.
NOT_FOR_US = {
    "test_take_terminates_on_an_infinite_stream_and_pulls_only_what_it_needs",
    "test_take_zero_pulls_nothing",
    "test_first_result_is_produced_before_later_input_is_read",
    "test_scan_emits_a_refined_result_per_record",
    "test_expand_is_lazy_per_record",
    "test_memory_is_flat_in_stream_length",
    "test_memory_measurement_detects_buffering",
    "test_python_api_rejects_host_floats",
    "test_fuzz_smoke",
    "test_f8_python_floor_matches_ci_and_docs",
}


class Talk:
    """The program with its input held open, asked and answered line by line."""

    def __init__(self, prog):
        self.p = real_popen(
            [BINARY, "--", prog], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0
        )

    def send(self, line):
        self.p.stdin.write(line.encode() + b"\n")
        self.p.stdin.flush()

    def hear(self, seconds=5):
        return test_jelq._readline_with_timeout(self.p.stdout, seconds).decode().rstrip("\n")

    def ends(self, seconds=5):
        return self.p.wait(timeout=seconds)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.p.kill()
        self.p.wait()
        for f in (self.p.stdin, self.p.stdout, self.p.stderr):
            try:
                f.close()
            except OSError:
                pass


def test_own_results_come_while_the_input_is_open():
    with Talk("filter(.i > 2) |> map(.i)") as t:
        for i in (1, 2, 3):
            t.send(f'{{"i":{i}}}')
        assert t.hear() == "3"
    with Talk("scan $acc + .a with 0") as t:
        total = 0
        for i in range(1, 4):
            t.send(f'{{"a":{i * 10**20}}}')
            total += i * 10**20
            assert t.hear() == str(total)


def test_own_take_ends_without_more_input():
    with Talk("expand([.i, .i]) |> take(3)") as t:
        t.send('{"i":1}')
        assert (t.hear(), t.hear()) == ("1", "1")
        t.send('{"i":2}')
        assert t.hear() == "2"
        assert t.ends() == 0  # the input is still open
    with Talk("take(0) |> count") as t:
        assert t.hear() == "0" and t.ends() == 0


def test_own_a_record_in_pieces():
    with Talk(".") as t:
        for part in (b'{"a":"\xc3', b'\xa9", "b":1', b"2.5", b"0}"):
            t.p.stdin.write(part)
            t.p.stdin.flush()
            time.sleep(0.05)
        t.p.stdin.write(b"\n")
        t.p.stdin.flush()
        assert t.hear() == '{"a":"é","b":12.50}'


def test_own_what_was_computed_is_written_before_an_error():
    p = real_run([BINARY, "1 / .", "-"], input=b"", capture_output=True, check=False)
    assert p.returncode == 1 and b"No such file" in p.stderr
    p = real_run([BINARY, "1 / ."], input=b"2\n4\n3\n8\n", capture_output=True, check=False)
    assert (p.returncode, p.stdout) == (1, b"0.5\n0.25\n") and b"input line 3: 1 / 3 has no exact" in p.stderr


def test_own_files_in_order_and_lines_counted_across_them():
    with tempfile.TemporaryDirectory() as d:
        a, b = Path(d) / "a", Path(d) / "b"
        a.write_text("1\n\n2")  # no newline at the end
        b.write_text('3\n"x"\n')
        p = real_run([BINARY, ". + 1", a, b], capture_output=True, check=False)
        assert p.stdout == b"2\n3\n4\n" and b"input line 5: cannot add" in p.stderr
        q = real_run([sys.executable, SCRIPT, ". + 1", a, b], capture_output=True, check=False)
        assert (p.returncode, p.stdout, p.stderr) == (q.returncode, q.stdout, q.stderr)
        for args in (
            [".", a, d],
            [".", a, d + "/none"],
            ["take(1)", a, d + "/none"],
            ["-f", d + "/none"],
            ["-f", d],
            ["-f"],
            [],
            ["--nope"],
            ["--no-pe", "."],
            ["--1"],
            ["-x"],
            ["-f", b],
        ):
            p = real_run([BINARY, *args], capture_output=True, check=False, stdin=subprocess.DEVNULL)
            q = real_run([sys.executable, SCRIPT, *args], capture_output=True, check=False, stdin=subprocess.DEVNULL)
            assert (p.returncode, p.stdout, p.stderr) == (q.returncode, q.stdout, q.stderr), (args, p, q)


def test_own_results_come_before_the_next_file_is_opened():
    with tempfile.TemporaryDirectory() as d:
        a, b = Path(d) / "a", Path(d) / "b"
        a.write_text("1")
        os.mkfifo(b)  # opening it waits for someone to write
        with real_popen([BINARY, ". + 1", a, b], stdout=subprocess.PIPE, bufsize=0) as p:
            try:
                assert test_jelq._readline_with_timeout(p.stdout, 5) == b"2\n"
                late = time.monotonic() + 5
                while True:  # without a reader, opening the pipe this way fails at once instead of waiting
                    try:
                        end = os.open(b, os.O_WRONLY | os.O_NONBLOCK)
                        break
                    except OSError:
                        assert time.monotonic() < late and p.poll() is None, "the second file was never opened"
                        time.sleep(0.01)
                os.write(end, b"5\n")
                os.close(end)
                assert p.communicate(timeout=5)[0] == b"6\n"
            finally:
                p.kill()


def test_own_empty_loop_with_more_steps_than_can_be_remembered():
    data = b'"' + b"a" * 100_000 + b'"\n'
    p = real_run([BINARY, 'test(., "(?:)*|x{100000}")'], input=data, capture_output=True, check=False, timeout=20)
    assert (p.returncode, p.stdout) == (0, b"true\n")


def test_own_patterns_that_once_differed():
    for pattern, texts in {
        "^(?:a|ab){2}+$": ["aba", "aa", "ab"],
        "^(?:[0-9]|[0-9]+-){2}+$": ["1-2", "12"],
        "^(?:a|ab){2,3}+c": ["abac", "aac"],
        "^(?>(?:a||b){0,3}(?<=[ab]))$": ["ba", "b"],
        "^(?>(?:a?|c){0,3}a)a$": ["ccaa", "aa"],
        "(){0,2}?(?(1)a|b)": ["a", "b"],
        "(?i)[\u0225-\U00011395]": ["\u0149", "\u1fc2", "a"],
        "(?<=a*){0}b": ["b"],
        "(?:(?<=a*)b){0}": ["b"],
        "(?(007)a)": ["a"],
        "^a{}$": ["a{}", "ab}", "a"],
        "(?i)^(.)\\1$": ["\u00e9\u00c9", "k\u212a", "\u03c3\u03a3", "\u03c3\u03c2", "\u00dfs", "aA", "a1"],
        "(?ia)^(.)\\1$": ["\u00e9\u00c9", "k\u212a", "aA", "@`"],
        "^(a|aa)+\\1" + "b" * 50 + "$": ["a" * 45],
    }.items():
        args = ["--", f"test(., {json.dumps(pattern)})"]
        data = "".join(json.dumps(t) + "\n" for t in texts).encode()
        p = real_run([BINARY, *args], input=data, capture_output=True, check=False, timeout=20)
        q = real_run([sys.executable, SCRIPT, *args], input=data, capture_output=True, check=False)
        assert (p.returncode, p.stdout, p.stderr) == (q.returncode, q.stdout, q.stderr), (pattern, p, q)


def test_own_patterns_that_were_slow():
    words = "|".join(f"w{i:03}" for i in range(40))
    for pattern, text in (
        ("[a-z]{1,64}(?=@)", "a" * 20_000),
        ("a{0,1000}(?<=a)$", "a" * 2000 + "b"),
        (f"^(?:(?!{words}).)*$", "ab " * 26_666),
        ("(?:a|b){0,300}+c", "ab" * 2000),
        ("^(['\"])(?:\\w|\\d|\\s)*\\1$", "'" + "1" * 200 + "!"),
        ("^(a)?(?:a|b|a)*(?(1)!|x)$", "a" * 200),
        ("(?:(?:x{1000}){0}c){1000}", "c" * 1000),
    ):
        p = real_run(
            [BINARY, "--", f"test(., {json.dumps(pattern)})"],
            input=json.dumps(text).encode(),
            capture_output=True,
            check=False,
            timeout=3,
        )
        want = b"true\n" if re.search(pattern, text) else b"false\n"
        assert (p.returncode, p.stdout) == (0, want), pattern


def test_own_no_total_when_memory_runs_out():
    limit = f'ulimit -v 250000; {{ cat; printf \'{{"a":"\'; head -c 600000000 /dev/zero; }} | "{BINARY}" "sum(.a)"'
    p = real_run(["bash", "-c", limit], input=b'{"a":1}\n' * 1000, capture_output=True, check=False)
    assert p.returncode != 0 and p.stdout == b"" and p.stderr


def test_own_arguments_that_are_not_utf8():
    env = {"LC_ALL": "C.UTF-8", "PATH": os.environ["PATH"]}
    for args in ([b".a", b"/nope\xff"], [b"--\xc3\xa9"], [b"--\xff"]):
        p, q = (
            real_run(c + args, input=b'"a"\n', capture_output=True, check=False, env=env)
            for c in ([BINARY.encode()], [sys.executable.encode(), SCRIPT.encode()])
        )
        if args[0] != b"--\xff":
            assert (p.returncode, p.stdout, p.stderr) == (q.returncode, q.stdout, q.stderr), (args, p, q)
        else:
            assert p.returncode == 2, p
    # A program is refused like a program file is, and not run with something else in place of the byte.
    for prog in (b'"\xff\xc3"', b"\xff", b'. == "\xe9"', b'{"\xff": 1}', b'test(., "\xff")', b'"\xf0\x9f\x98"'):
        p = real_run([BINARY.encode(), prog], input=b'"a"\n', capture_output=True, check=False, env=env)
        assert (p.returncode, p.stdout) == (2, b"") and b"program is not valid UTF-8 (byte " in p.stderr, (prog, p)


def test_own_only_json_white_space_is_blank():
    p = real_run([BINARY, "sum(.)"], input=b"1\n\n \t\r\n 2 \r\n", capture_output=True, check=False)
    assert (p.returncode, p.stdout, p.stderr) == (0, b"3\n", b"")
    for odd in ("\u00a0", "\f", "\v", "\u2028", "\u0085", "\x1c", "\u3000"):
        for line in (odd, odd + "2", "2" + odd):
            p = real_run([BINARY, "sum(.)"], input=f"1\n{line}\n".encode(), capture_output=True, check=False)
            assert p.returncode == 1 and p.stderr.startswith(b"jelq: input line 2: invalid input"), (line, p)


def test_own_line_numbers_with_blank_lines_first():
    with tempfile.TemporaryDirectory() as d:
        f = Path(d, "in")
        for data, line in ((b"\n?\n", 2), (b"\n\n1\n?", 4), (b"?", 1), (b"1\n\n?\n", 3)):
            f.write_bytes(data)
            for args in ([str(f)], []):
                p = real_run([BINARY, ".", *args], input=data, capture_output=True, check=False)
                assert p.returncode == 1 and b"input line %d: " % line in p.stderr, (data, args, p)


def test_own_growing_accumulators():
    n = 200_000
    data = b"".join(b'{"n":%d,"s":"%s"}\n' % (i, b"ab" * (i % 30)) for i in range(n))
    for prog, want in (
        ("acc [$acc, .] with null |> length(.)", b"2\n"),
        ("acc {t: $acc.t + .n, l: [.s, $acc.l]} with {t: 0} |> .t", b"19999900000\n"),
        ("acc [$acc, .] with null by .n % 3 |> map([.key, .value[1].n])", b"[0,199998]\n[1,199999]\n[2,199997]\n"),
        ("scan [$acc, .n] with null |> map(.[1]) |> sum(.)", b"19999900000\n"),
        ('filter(.n % 1000 == 0) |> acc $acc + .s with "" |> length(.)', b"3980\n"),
    ):
        t = time.perf_counter()
        p = real_run([BINARY, prog], input=data, capture_output=True, check=False, timeout=60)
        assert (p.returncode, p.stdout, p.stderr) == (0, want, b""), (prog, p)
        assert time.perf_counter() - t < 10, prog


def test_own_case_study_on_real_data():
    data = REPO / "casestudy" / "data" / "deposits-2026-11-30.ndjson"
    for prog in sorted((REPO / "casestudy" / "programs").glob("*.jelq")):
        p, q = (
            real_run([*c, "-f", prog, data], capture_output=True, check=False)
            for c in ([BINARY], [sys.executable, SCRIPT])
        )
        assert p.returncode == 0 and p.stdout and p.stdout == q.stdout, prog


def peak_kb(prog, lines):
    """Largest memory the program held, in KB, after reading made-up records."""
    p = real_popen([BINARY, prog], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        for i in range(0, lines, 1000):
            p.stdin.write(
                b"".join(
                    b'{"id":"%d","amount":%d,"tags":["a","b","c"]}\n' % (k, 10**30 + k) for k in range(i, i + 1000)
                )
            )
        p.stdin.flush()
        time.sleep(0.5)  # the last of it is still in the pipe
        return next(
            int(x.split()[1]) for x in Path(f"/proc/{p.pid}/status").read_text().splitlines() if x.startswith("VmHWM")
        )
    finally:
        p.stdin.close()
        p.wait()


def test_own_memory_is_flat_in_stream_length():
    for prog in (
        "filter(.amount > 1000) |> map({id: .id, v: .amount}) |> sum(.v)",
        "scan {n: $acc.n + 1, s: $acc.s + .amount, last: .id} with {n: 0, s: 0, last: null}",
        'map(test(.id, "9+$")) |> count by .',
    ):
        small, large = peak_kb(prog, 5_000), peak_kb(prog, 200_000)
        assert large < small * 1.2 + 500, (prog, small, large)
    # The same measurement does see a program that keeps every key.
    assert peak_kb("count by .id |> count", 200_000) > 10 * peak_kb("count by .id |> count", 5_000)


def test_own_long_numbers_take_no_absurd_time():
    """Two numbers of a million digits through every operation, checked against Python's int."""
    a, b = int("7" * 1_000_000), int("3" * 500_000 + "1")
    data = f'{{"a":{a},"b":{b}}}'.encode()
    want = {".a + .b": a + b, ".a * .b": a * b, ".a // .b": a // b, ".a % .b": a % b, "int(hex(.a)) - .a": 0}
    for prog, x in want.items():
        t = time.perf_counter()
        p = real_run([BINARY, prog], input=data, capture_output=True, check=False)
        spent = time.perf_counter() - t
        assert p.stdout == str(x).encode() + b"\n", (prog, p.stderr)
        assert spent < 20, (prog, spent)


def test_own_patterns_that_hang_python_finish():
    for pattern, text, want in (
        (r"(a+)+$", "a" * 5000 + "!", b"false\n"),
        (r"(a|aa)+b", "a" * 5000, b"false\n"),
        (r"(.*)*x$", "a" * 3000, b"false\n"),
        (r"(?:a?){30}a{30}", "a" * 30, b"true\n"),
        (r"(?>a*)b", "a" * 100_000, b"false\n"),
        (r"a*+b", "a" * 100_000, b"false\n"),
        (r"(?=a*$)b", "a" * 100_000, b"false\n"),
        (r"(?=(?:a(?=a*))*$)b", "a" * 1000, b"false\n"),
        (r"(?:(?!a*b)a)*c", "a" * 20_000, b"false\n"),
        (r"(?:(?>(?:a|aa)+)|b)*c", "a" * 20_000, b"false\n"),
        (r"^(a*)\1b$", "a" * 100_000, b"false\n"),
        (r"(?i)^(a*)\1b$", "a" * 50_000 + "A" * 1000, b"false\n"),
    ):
        t = time.perf_counter()
        p = real_run(
            [BINARY, f"test(., {json.dumps(pattern)})"],
            input=json.dumps(text).encode(),
            capture_output=True,
            check=False,
            timeout=60,
        )
        assert p.stdout == want, (pattern, p)
        assert time.perf_counter() - t < 10


def test_own_input_that_is_not_there_yet():
    """Whoever shares the pipe may have left it in non-blocking mode: nothing to read yet is not the end."""
    r, w = os.pipe()
    os.set_blocking(r, False)
    p = real_popen([BINARY, "sum(.)"], stdin=r, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    os.close(r)
    for part in (b"1\n2", b"00\n", b"", b"1000\n38"):
        time.sleep(0.12)
        os.write(w, part)
    os.close(w)
    out, err = p.communicate(timeout=10)
    assert (p.returncode, out, err) == (0, b"1239\n", b"")


def test_own_limits():
    """The limits that the README gives, and that what is past them is refused and not cut short."""
    deep = lambda a, b, n: (a * n + "1" + b * n).encode()
    for a, b in (("[", "]"), ('{"a":', "}")):
        for prog, most, says in (
            (".", 995, b"output nested too deeply"),
            ("count by . |> .value", 996, b"value nested too deeply"),
            (". == .", 996, b"value nested too deeply"),
            (". != .", 996, b"value nested too deeply"),
            ("type(.)", 9994, b"input nested too deeply"),
        ):
            p, q = (
                real_run([BINARY, prog], input=deep(a, b, n), capture_output=True, check=False)
                for n in (most, most + 1)
            )
            assert (p.returncode, p.stderr) == (0, b""), (a, prog, p)
            assert q.returncode == 1 and q.stdout == b"" and says in q.stderr, (a, prog, q)
    for start in (
        "shift(1, 10000)",
        "shift(1, -10000)",
        "shift(0, -10000)",
    ):  # too long to write: an error, not 10^14 zeros
        p = real_run([BINARY, f"acc $acc * $acc with {start}"], input=b"1\n" * 30, capture_output=True, check=False)
        assert (p.returncode, p.stdout) == (1, b"") and p.stderr.startswith(b"jelq: out of memory"), (start, p)
    for start in ("shift(1, 10000)", "shift(1, -10000)"):
        p = real_run(
            [BINARY, f"scan $acc * $acc with {start} |> . > 0"], input=b"1\n" * 60, capture_output=True, check=False
        )
        assert p.returncode == 1 and p.stdout == b"true\n" * 46 and b"input line 47: " in p.stderr, p
    p = real_run(
        [BINARY, "fromdate(.)"],
        input=b'"2024-01-01T00:00:00.' + b"1" * 30 + b'+24:00"',
        capture_output=True,
        check=False,
    )
    assert p.stderr.endswith(b"offset '+24:00' in '2024-01-01T00:00:00." + b"1" * 20 + b"'\n"), p


def test_own_program_files():
    with tempfile.TemporaryDirectory() as d:
        f = Path(d, "p.jelq")
        for text, want in (
            (b"# a sum\nsum(.)\n", (0, b"3\n", b"")),
            (b"", None),
            (b"# nothing\n", None),
            (b"\xef\xbb\xbfsum(.)", None),
            (b"sum(.) # \xe9", (2, b"", b"not valid UTF-8 (byte 10)")),
            (b"\xf0\x9f\x98", (2, b"", b"not valid UTF-8 (byte 1)")),
        ):
            f.write_bytes(text)
            p = real_run([BINARY, "-f", str(f)], input=b"1\n2\n", capture_output=True, check=False)
            if want is None:
                q = real_run([sys.executable, SCRIPT, "-f", str(f)], input=b"1\n2\n", capture_output=True, check=False)
                assert (p.returncode, p.stdout, p.stderr) == (q.returncode, q.stdout, q.stderr), (text, p, q)
            else:
                assert (p.returncode, p.stdout) == want[:2] and want[2] in p.stderr, (text, p)


def test_own_patterns_that_would_take_hours_are_given_up():
    """Only what can't be remembered is left to run plainly, and that ends in an error: never in a wrong answer."""
    runs = []
    try:
        for pattern, text in (
            (r"^(?:(a)|a|aa)+\1?(?(1)b|c)$", "a" * 200),
            (r"^(a|aa)+\1b$", "a" * 200),
        ):
            args = [BINARY, "--", f"test(.s, {json.dumps(pattern)}) |> count by ."]
            data = b'{"s":"b"}\n' + json.dumps({"s": text}).encode()
            runs.append(real_popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
            runs[-1].stdin.write(data)
            runs[-1].stdin.close()
            runs[-1].stdin = None
        for p in runs:
            out, err = p.communicate(timeout=120)
            assert (p.returncode, out) == (1, b""), (p.args, out, err)
            assert err.startswith(b"jelq: input line 2: test() gave up: this pattern takes too long on this text"), err
    finally:
        for p in runs:
            if p.poll() is None:
                p.kill()
                p.communicate()


def main():
    for m in (test_jelq, test_audit):
        m.subprocess = Sub()
    assert real_run([BINARY, "--version"], capture_output=True, check=False).stdout.startswith(b"jelq-blood ")
    test_jelq.run_lines, test_jelq.compile_program = run_lines, compile_program
    tests = [
        (n, f) for m in (test_jelq, test_audit) for n, f in vars(m).items() if n.startswith("test_") and callable(f)
    ]
    tests += [(n, f) for n, f in globals().items() if n.startswith("test_own")]
    failed, skipped, done = [], 0, {}

    def one(name, fn):
        t = time.perf_counter()
        try:
            fn()
            done[name] = (None, time.perf_counter() - t)
        except BaseException as e:  # noqa: BLE001
            done[name] = (f"{type(e).__name__}: {str(e)[:600]}", time.perf_counter() - t)

    threads = []
    for name, fn in tests:
        if name in NOT_FOR_US:
            skipped += 1
            continue
        th = threading.Thread(target=one, args=(name, fn))
        threads.append(th)
    for i in range(0, len(threads), 4):
        for th in threads[i : i + 4]:
            th.start()
        for th in threads[i : i + 4]:
            th.join()
    for name, (why, spent) in done.items():
        if why or spent > 5:
            print(f"{'FAIL' if why else 'slow'}  {name} ({spent:.1f} s) {why or ''}")
        if why:
            failed.append(name)
    print(f"{len(done) - len(failed)}/{len(done)} passed, {skipped} not for a program of its own")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
