# Jelq in Blood

[Jelq](../README.md) 0.3.0, rewritten in [Blood](https://github.com/anomalyco/blood). Same language, same answers, same error
messages and exit codes as `jelq.py`, as one program of about 540 KB that needs no Python. [`jelq.py`](../jelq.py) stays the
reference: where the two differ, this one is wrong, apart from the differences listed below.

## Build and check

```sh
git clone --depth 1 https://github.com/anomalyco/blood ~/blood
sh ~/blood/tools/install/install.sh --version 0.0.30  # into ~/.blood; needs clang 16 or later to build programs
export PATH="$HOME/.blood/bin:$PATH"
cd blood                                              # this folder
blood build -o jelq                                   # about 2 seconds
./jelq 'sum(.price * .qty) by .sku' sales.ndjson

blood test                                            # the long-number arithmetic
python3 check/diff.py .. ./jelq 100000 1              # random programs through both versions (N, seed)
KINDS=long python3 check/diff.py .. ./jelq 5000 1     # numbers of thousands of digits
KINDS=hang python3 check/diff.py .. ./jelq 1000 1     # long texts and slow patterns
python3 check/jelq_suite.py .. ./jelq                 # Jelq's own tests, plus streaming and memory
python3 check/bench.py .. ./jelq 1000000 3 /usr/bin/jq jaq
```

Built and tested on Linux x86-64 only. Build in a normal local folder. The comparison needs Python 3.13, whose JSON and pattern messages are copied;
under another Python the answers agree but some messages are worded differently.

## What was checked

On 1 January 2027, with Python 3.13.18, against jelq.py at commit 655f55c:

- **No wrong total was found in any run.** One wrong `true`/`false` was: `test()` answered differently from Python for a rare kind of
  pattern, a lazy loop over something that can match nothing, followed by a part that depends on that group, like
  `(){0,2}?(?(1)a|b)`. It is fixed, and `check/diff.py` now has a kind of program that looks for it ("loops").
- **Random programs:** 219,945 on this version: 219,714 the same, 231 known differences (below), nothing else. About 60%
  ran clean; the others are programs that should fail, compared by message and exit code. Earlier builds went through about
  a million more.
- **Numbers of thousands of digits:** 2,000 programs, 0 different.
- **Hard patterns:** 2,456 programs, 0 different. Another 44 couldn't be compared, because jelq.py took over a second.
- **Jelq's own tests, plus ours for streaming, memory and arguments:** 69 of 69 passed. 10 more were skipped because they look inside
  Python or at the repository.
- **Real data:** Jelq's case study of 2,100 Monad deposits, 3 programs, same output.

Speed, on a 4-core cloud machine (Intel Xeon), 1,000,000 records a job, median of 3, with jq 1.7 and jaq 3.3.0. It was measured on an
earlier build of the same day; the changes since are in the patterns of `test()`, which these jobs don't use, and in when output is written between files. "Wrong" means the total isn't exact.

| Job | Tool | Seconds | Peak memory | Answer |
|---|---|---|---|---|
| filter and reshape | jelq in Blood | 0.33 | 2 MB | right |
| filter and reshape | jelq.py | 4.05 | 15 MB | right |
| filter and reshape | jq | 2.18 | 3 MB | right |
| filter and reshape | jaq | 2.79 | 137 MB | right |
| one sum (wei) | jelq in Blood | 0.28 | 2 MB | right |
| one sum (wei) | jelq.py | 2.65 | 15 MB | right |
| one sum (wei) | jq | 1.90 | 4 MB | **wrong** |
| one sum (wei) | jaq | 1.30 | 137 MB | right |
| sum by 1,000 accounts | jelq in Blood | 0.33 | 3 MB | right |
| sum by 1,000 accounts | jelq.py | 3.60 | 16 MB | right |
| sum by 1,000 accounts | jq | 4.34 | 3 MB | **wrong** |
| sum by 1,000 accounts | jaq | 1.99 | 137 MB | right |
| one sum (prices) | jelq in Blood | 0.20 | 2 MB | right |
| one sum (prices) | jelq.py | 2.87 | 15 MB | right |
| one sum (prices) | jq | 1.35 | 4 MB | **wrong** |
| one sum (prices) | jaq | 1.21 | 90 MB | **wrong** |
| price times quantity, by shop | jelq in Blood | 0.24 | 2 MB | right |
| price times quantity, by shop | jelq.py | 4.60 | 15 MB | right |
| price times quantity, by shop | jq | 3.94 | 3 MB | **wrong** |
| price times quantity, by shop | jaq | 2.22 | 90 MB | **wrong** |

It isn't faster at everything: dividing numbers of millions of digits takes about twice as long as in Python.

## Known differences from jelq.py

Every one of these stops or refuses. None gives another amount.

- **Out of memory:** jelq.py says "out of memory" and exits with 1. Blood can't catch that, so this version prints
  a line starting "blood trap: arena_out_of_memory" with a list of addresses and exits with 101. Up to 64 KB of results that were
  computed just before may not have been written.
- **Nesting limits:** how deep values and programs may be nested depends on Python's stack in jelq.py. Here the limits
  are fixed: 9,994 levels in the input, 996 for writing, comparing and grouping, 3,000 steps in a chain such as
  `1 + 1 + 1`. Comparing goes deeper than in Python (497).
- **`\N{...}` in a test() pattern** (a character by its name) is refused with a message.
- **An exponent of about 19 digits or more**, like `1e99999999999999999999`: jelq.py stops with Python's own InvalidOperation
  (a raw traceback when it is in the program). This version gives the message meant for it, "exceeds the exponent-notation limit".
- **`test()` with a pattern that starts with `(?a:`**: Python's `re.search` can miss a match there, a slip in Python.
  This version finds it.
- **An accumulator that refers to itself twice**, like `acc [$acc, $acc]`: jelq.py shares the two halves, this version
  copies them, so it runs out of memory after about 30 records.
- **Warnings:** Python prints a FutureWarning or DeprecationWarning for some odd patterns. This version doesn't.
- **`--version`** says `jelq-blood`.

Some patterns can still take very long on hostile text, as SPEC.md §5b says: those with back-references, conditions or
atomic groups. Other patterns can't here, even ones that hang Python, like `(a+)+$`, unless the text is enormous: the memory of what
failed stops at 1 GB (steps in the pattern times bytes in the text, past 8 billion), and beyond that it is a plain run, like Python's.

## How it is made

| File | What it does |
|---|---|
| `mag.blood`, `ntt.blood` | Whole numbers of any length, nine digits to a limb; long multiplication and division |
| `num.blood` | Exact decimals with the scale kept, rounding where asked, hex |
| `heap.blood` | Where a record's values live, and how totals outlive a record |
| `json.blood`, `text.blood`, `tables.blood` | JSON in and out, text, and Python's character tables (made by `tools/make_tables.py`) |
| `regex_parse.blood`, `regex.blood` | The patterns of `test()` |
| `parse.blood`, `eval.blood`, `run.blood`, `main.blood` | Programs, expressions, stages, and the command line |

Blood has no 128-bit or unlimited whole numbers, so the number engine is written here. Its own pattern package isn't used, because
`test()` has to follow Python's rules exactly.

Blood stops the program when a whole-number calculation overflows, so a slip there shows up as a crash and not as a wrong
total. Blood is pre-alpha (0.0.30): a later version may need changes to this code.
