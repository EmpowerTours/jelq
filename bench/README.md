# Jelq vs jq, gojq, jaq — methodology

Two scripts, both reproducible. Neither one lets Jelq grade itself.

```sh
bench/fetch.sh                 # pinned binaries into bench/bin/ (jq SHA-256 verified)
python3 bench/compare.py       # correctness  -> results/correctness.md
python3 bench/perf.py 1000000  # performance  -> results/perf.md   (CPU-heavy, minutes)
```

## Tools

| Tool | Version | Source |
|---|---|---|
| jq | 1.7 | Ubuntu 24.04 package (still the default on many machines) |
| jq | 1.8.2 | GitHub release `jq-linux-amd64`, SHA-256 checked against `sha256sum.txt` |
| gojq | 0.12.20 | GitHub release tarball (no published checksum) |
| jaq | 3.2.0 | GitHub release `x86_64-unknown-linux-gnu` (no published checksum) |
| Jelq | 0.1 | this repo, CPython 3.12 |

These were the latest releases on 2026-11-30.

## Rules for fairness

1. **Independent oracle.** Every expected value is computed with Python `int`, never with
   Jelq. Outputs are compared as numbers, so `1e+30` counts as equal to
   `1000000000000000000000000000000`. A tool is never marked wrong for formatting.
2. **Best idiom wins.** Each jq-family tool may try several idiomatic programs for a task.
   Its *best* result is scored. Example: gojq's README form of exact division,
   `(.a - .a % 3) / 3`. Hex parsing has no builtin anywhere, so the jq family gets a
   hand-written `explode | reduce` decoder.
3. **No flattering inputs.** Operands are non-round (e.g. `(10^20+7)*(10^20+9)`). Round
   numbers like `10^20*10^20` let float tools print `1e+40`, which happens to read back as
   the exact answer.
4. **Three outcomes.** *exact*, *loud error* (non-zero exit, nothing corrupted), or
   *silently wrong* (exit 0, different value). Only the last is a failure of trust.
5. **Speed is never reported without correctness.** Every timed output is checked
   against the oracle, so a fast wrong answer shows up as wrong.
6. **Integer vs non-integer answers are scored separately.** When the exact answer is not
   an integer (an average, `0.1 + 0.2`, JavaScript's `1e+21`), Jelq refuses by design.
   That table measures *refuse vs approximate*, not capability.

## Known limits of this comparison

- One machine (4-core laptop i7-10510U, WSL2), shared with other work, so treat times
  as ±10%. Peak RSS comes from GNU `time -f %M`.
- 15 + 3 hand-written cases are not exhaustive. They cover the operations that appear
  in wei, ID and counter pipelines. Add cases to `CASES` in `compare.py`.
- Jelq is a Python reference interpreter. Its speed reflects that, not the design.
