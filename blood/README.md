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
echo '{"sku":"a","price":0.07,"qty":3}' | ./jelq 'sum(.price * .qty) by .sku'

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

- **Amounts:** no wrong amount was found in any run, and a separate review that read the number code line by line against jelq.py, with
  some 90,000 runs of its own, found none.
- **Against answers worked out separately:** a third evaluator, written from SPEC.md alone without looking at either version, with numbers of its
  own on plain whole numbers, agreed with both on every amount, date and group: 345,000 programs over 7.6 million records on an earlier
  build of the day, and 37,000 more on this one. So did every day from year 1 to 9999.
- **Patterns:** some rare patterns of `test()` did answer wrong in earlier versions, which could put a wrong record in a total: loops
  whose rounds can't be taken back (`{2}+`), atomic groups around loops that can match nothing, lazy loops over nothing, and sets that
  reach past U+FFFF without case. They are fixed, and `check/diff.py` has kinds of programs that find each of them ("loops", "nest", "sets").
  A second review of the patterns alone, with 3.7 million of them, then found no wrong answer, and two kinds that were slow, since fixed.
- **Random programs:** 239,980 on this version: 239,039 the same, 941 known differences (below), nothing else. About two thirds
  ran clean; the others are programs that should fail, compared by message and exit code. Earlier builds went through about
  a million and a half more.
- **Numbers of thousands of digits:** 2,000 programs, 0 different.
- **Hard patterns:** 2,463 programs, 0 unexpected differences. Another 37 couldn't be compared, because jelq.py took over a second.
- **Jelq's own tests, plus ours for streaming, memory and arguments:** 74 of 74 passed. 10 more were skipped because they look inside
  Python or at the repository.
- **Real data:** Jelq's case study of 2,100 Monad deposits, 3 programs, same output.
- **Hostile input:** 820,000 damaged JSON texts, 100,000 damaged UTF-8 sequences, 590,000 damaged patterns and 475,000 damaged programs
  on an earlier build of the day: each accepted or refused as it should be, without a crash.
- **Size:** 600,000,000 records (6 GB) through one `sum`, to the last digit, and a single record of 2.3 GB.
- **Memory errors:** 150,000 random programs on builds with Clang's address and undefined-behaviour checks: none.
- **Faults:** memory limits from nothing to plenty, and failing reads, writes and allocations, some 1,200 runs: the right answer, or an error and a
  status that isn't 0. 300 kills at random moments: only whole results, apart from the last one. 150 copies at once: all right.
- **Broken and cut input, missing files, full disks, wrong options, readers that stop:** 73 commands, the same as jelq.py apart from what is below.

Speed, on a 4-core cloud machine (Intel Xeon), 1,000,000 records a job, median of 3, with jq 1.7 and jaq 3.3.0. It was measured on an
earlier build of the same day; one more run on this version gave the same times to within 0.02 s. "Wrong" means the total isn't exact.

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

It isn't faster at everything: dividing numbers of millions of digits takes about twice as long as in Python, and so does gluing
thousands of records into one text of tens of megabytes (51 seconds against 20 for 60 MB).

## Known differences from jelq.py

None of these gives another amount. In most of them this version stops or refuses, with an error and a status that isn't 0.

- **Out of memory:** jelq.py says "out of memory" and exits with 1. Blood can't catch that, so this version prints
  a line starting "blood trap: arena_out_of_memory" with a list of addresses and exits with 101. Up to 64 KB of results that were
  computed just before may not have been written.
- **Nesting limits:** how deep values and programs may be nested depends on Python's stack in jelq.py. Here the limits
  are fixed: 9,994 levels in the input, 996 for writing, comparing and grouping, 3,000 steps in a chain such as
  `1 + 1 + 1`. Comparing goes deeper than in Python (497). Groups in a pattern: 400, where Python takes some 480.
- **Patterns that are refused, with a message:** `\N{...}` (a character by its name); a condition on a group inside that same group,
  like `((a)(?:|(?(1)x|y)))`, where Python can see an attempt that was given up; and patterns of more than 2,000,000 steps,
  like `a{3000000}`.
- **An exponent of about 19 digits or more**, like `1e99999999999999999999`: jelq.py stops with Python's own InvalidOperation
  (a raw traceback when it is in the program). This version gives the message meant for it, "exceeds the exponent-notation limit".
  A result whose exponent passes 900,000,000,000,000,000 stops with "exponent out of range"; Python's own limit is a little higher, and
  a zero never reaches it there. It takes some 47 squarings in a row.
- **Results too big for Python's memory but not for this version's**, like `. / .` of a number with ten trillion digits, are given here.
- **`test()` with a pattern that starts with flags of its own for letters**, `(?a:...)` or `(?u:...)`, like `(?a)(?u:\w)` on "é": Python's
  `re.search` can miss a match there, a slip in Python (`re.match` finds it). This version finds it.
- **An accumulator that refers to itself twice**, like `acc [$acc, $acc]`: jelq.py shares the two halves, this version
  copies them from time to time, so it runs out of memory after a few thousand records, or a few dozen with long ones.
- **Blank lines:** a line of a no-break space, a form feed or another blank that isn't JSON's own (space, tab, CR) is an error here,
  as is one of these beside a value. jelq.py 0.3.0 skips it without a word.
- **A program argument that isn't UTF-8** is refused here, as SPEC.md §5 says of program files. jelq.py 0.3.0 runs it with something else in
  place of the byte, and in a locale that isn't UTF-8 it misreads every letter outside ASCII.
- **A pipe in non-blocking mode** as input, when nothing is there yet: this version stops with "Resource temporarily unavailable". jelq.py 0.3.0
  takes it for the end of the input, so it can print the total of a part of the records.
- **A file-size limit** (`ulimit -f`) ends this version by a signal (SIGXFSZ), with what was written until then in the file.
- **Warnings:** Python prints a FutureWarning or DeprecationWarning for some odd patterns. This version doesn't.
- **Closed input or output** (`<&-`, `>&-`): Blood puts /dev/null in its place, so this version reads nothing, or its results go nowhere,
  without an error. jelq.py stops with a traceback.
- **`--version`** says `jelq-blood`.

Some patterns can still take very long on hostile text, as SPEC.md §5b says: those with back-references or conditions,
and those that have both an atomic group (or a possessive loop) and a loop that can match nothing, anywhere in the pattern, like
`^(?>x)(a+)+$(?:b?)*`. Other patterns can't here, even ones that hang Python, like `(a+)+$`, unless the text is enormous: the memory of what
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
