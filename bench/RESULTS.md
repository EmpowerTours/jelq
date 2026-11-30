# Results — 2026-11-30 (Jelq 0.2, exact decimals)

Full tables: [results/correctness.md](results/correctness.md) and [results/perf.md](results/perf.md).
Method and fairness rules: [README.md](README.md).

## Summary

| | A. Big-integer tasks correct (of 15) | B. Decimal-money tasks correct (of 9) | 1M-record speed | Streams |
|---|---|---|---|---|
| **jq 1.7** | 4 | 1 | fast | yes (needs `--unbuffered` for live pipes) |
| **jq 1.8.2** (latest) | 5 | 1 | fast | yes (needs `--unbuffered` for live pipes) |
| **gojq 0.12.20** | **15** | 1 | mid; grouped sum 114 s | yes |
| **jaq 3.2.0** | 14 | 1 | fastest | yes on stdin; reads a whole *file* into memory |
| **Jelq 0.2** (Python) | **15** | **9** | jq-class, about 2× slower than jaq | yes |

Every incorrect result in both tables is a wrong value printed with exit code 0. None of
the other tools ever refused.

## What the data supports

1. **jq is unsafe for big-integer arithmetic, including the latest release.** jq 1.8.2 is
   silently wrong on 10 of 15 integer tasks. The cases are ordinary: summing wei (`3e+18`
   for `3000000000000000003`), uint256 minus 1, `10^30 % 7` (returns `0`), and per-account
   totals.
2. **gojq matches Jelq on integer exactness** (15/15, including a hand-written hex
   decoder). Jelq has no advantage over gojq on integer-only tasks.
3. **On decimal money, Jelq is the only correct tool tested.** All four others store decimals
   as binary floats, so ordinary amounts come out wrong:

   | Task | Exact | jq / gojq / jaq print |
   |---|---|---|
   | ten payments of 0.1 | `1.0` | `0.9999999999999999` |
   | 0.07 × 100 (dollars → cents) | `7.00` | `7.000000000000001` |
   | 0.1 + 0.2 | `0.3` | `0.30000000000000004` |
   | 123456789012345678.91 + 0.01 | `123456789012345678.92` | `123456789012345680` / `1.2345678901234568e17` |
   | average of 10¹⁸+1 and 10¹⁸+2 | `1000000000000000001.5` | `1000000000000000000` (gojq) / `1e18` |
   | 1M decimal prices, summed | `5001275192.63` | `5001275192.630049` |
   | 19.99 × 3 | `59.97` | `59.97` ✅ (floats are sometimes right) |

   For `1 / 3`, which has no exact decimal answer, the others print `0.3333333333333333`
   and Jelq stops: *"has no exact decimal result (round explicitly with div(a, b, places))"*.
   Rounding in Jelq happens only where the program asks for it, half to even.
4. **Speed is not a weakness at this scale, despite Jelq being Python.** On 1M records
   (132 MB) Jelq runs at about jq and gojq speed. jaq is about 2× faster. gojq's grouped sum
   is 16× slower than Jelq's (114 s vs 7 s). That cost comes from gojq's object update, not
   from big integers: the same data with amount `7` is just as slow. On a 1M decimal-price
   sum run back to back under the same load: jaq 2.7 s, jq 4.5 s, gojq 6.1 s, Jelq 7.6 s.
   Only Jelq's total was right.
5. **Adding decimals did not slow integers down.** I checked this side by side in one process:
   decoding took the same time (0.65 s per 100k records either way), and plain-number
   formatting adds about 0.4 s per million numbers.
6. **Everyone streams.** Memory stays flat on stdin for every tool. jaq loads the whole
   file when given a file path. jq buffers its output to pipes unless you pass `--unbuffered`.

## So what is Jelq's claim, honestly?

> **Exact money and big-integer stream processing that fails closed.** Every JSON number
> is held exactly as written. The arithmetic is exact. A result that has no exact form
> stops the run and names the line, and rounding happens only where the program says.
> In this suite, every other tool printed a wrong amount with exit code 0 on 8 of 9
> decimal-money tasks.

The other tools can partly work around this with an explicit `* 100 | round / 100`,
*if* the user remembers to and knows the scale. Even then it fails once an amount has
more than about 15–17 significant digits (`123456789012345678.91` cannot even be stored).

Where it matters: payouts, reconciliation, invoices, balances, ledgers. Where it doesn't:
exploring logs, where gojq or jaq are faster and far richer.

## Caveats

- A single shared 4-core laptop (WSL2). Timing varied up to about 2.5× with load from other
  jobs (load average 3.4 during the re-check). The large gaps (gojq's grouped sum, the
  wrong answers) are robust; the small time differences are not.
- 24 hand-written cases are not exhaustive. Table B was written to show decimal behavior.
  One of its rows (19.99 × 3) is a case floats get right, kept to show they aren't always
  wrong. Correctness results are all-or-nothing per case and don't depend on the machine.
- Jelq 0.2 is a reference interpreter with no users. The other tools are mature, have far
  more features, and have years of production use.
