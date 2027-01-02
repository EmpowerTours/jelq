# Jelq 0.3 — Specification

Jelq is a pipeline language over a stream of JSON records (NDJSON). It has two invariants,
and anything that would break either one is left out of the language:

- **I1 Exact numbers.** The only number type is the exact decimal 𝔻 = { c·10ᵉ : c, e ∈ ℤ }.
  Every JSON number is held exactly as written. No input, operator or builtin produces an
  approximate number. A result with no exact decimal form (1/3) is an error. Rounding
  happens only when the program calls `round` or `div`.
- **I2 Streaming.** Every stage is a lazy stream transformer. No construct buffers the
  stream. Memory is O(largest record + accumulator state). It never grows with stream length.

## 1. Values

```
V ::= null | true | false | d ∈ 𝔻 | s ∈ String | [V, …] | {s: V, …}
```

`true` and `false` are not numbers (`true == 1` is `false`; `true + 1` is an error).
A number carries a **scale**, i.e. how it is written: `0.10` and `0.1` are equal (`==`,
grouping) but print as written. Results follow the usual decimal rules: `+ -` keep the
larger scale (`0.10 + 0.2 = 0.30`), and `*` adds the scales (`0.07 * 100 = 7.00`).
Negative zero becomes zero.

**Input decoding.** Each non-blank line is one JSON text. Blank means JSON's own white space (space, tab, CR), so a
line with, say, only a no-break space is an error. Every JSON number (`42`,
`19.99`, `1.0`, `1e18`, `1e+21`) decodes exactly to the decimal it denotes. `NaN` and
`Infinity` are rejected. Duplicate object keys: the last one wins. There is no digit cap.
One guard exists, and it is not a precision limit: a number written **in exponent
notation** may not exceed magnitude 10^±10000. `1e999999999` is 11 bytes, but adding 1
to it would build a billion-digit number. Numbers written out in full have no limit,
because their cost is their length.

**Reference representation.** Numbers are libmpdec decimals (Python `decimal`, base 10¹⁹
limbs). Because the limbs are decimal, converting decimal text to and from numbers is
linear. CPython's binary `int` would be superlinear here, and it is capped at 4300 digits
by default. `+ - * // %` run in one context with unbounded precision that traps `Inexact`
and `Rounded`. A rounding bug therefore aborts the run instead of corrupting a value.
`/` is computed at a precision proven sufficient (§3). Hex conversion (`int("0x…")`,
`hex()`) splits the work in halves recursively, with multiplications by powers of 16.

Measured costs (4-core laptop): two 4M-digit integers parsed, summed and printed in 0.14 s.
A 1M-hex-digit round trip takes 3.4 s. Huge-by-huge `/ // %` is the slowest operation
(≈3 s for 4M ÷ 4M digits).

**Output encoding.** One compact JSON text per line. Numbers always print in plain
notation (`1e+21` prints as `1000000000000000000000`), with their scale.

## 2. Grammar (EBNF)

```
program   = stage { "|>" stage } ;

stage     = "filter" "(" expr ")"
          | "map"    "(" expr ")"
          | "expand" "(" expr ")"
          | "take"   "(" NUMBER ")"                  (* a non-negative integer *)
          | ("acc" | "scan") step-expr "with" expr [ "by" expr ]
          | ("sum" | "min" | "max") "(" expr ")" [ "by" expr ]
          | "count" [ "by" expr ]
          | expr                                   (* bare expr ≡ map(expr) *)
          ;

expr      = or { "??" or } ;
or        = and { "or" and } ;
and       = not { "and" not } ;
not       = "not" not | cmp ;
cmp       = add [ ("=="|"!="|"<"|"<="|">"|">=") add ] ;     (* non-associative *)
add       = mul { ("+"|"-") mul } ;
mul       = unary { ("*"|"/"|"//"|"%") unary } ;
unary     = "-" unary | postfix ;
postfix   = primary { "." NAME | "." STRING | "[" expr "]" } ;
primary   = NUMBER | STRING | "true" | "false" | "null"
          | "." [ NAME | STRING ]                  (* no space between . and NAME *)
          | "$acc"                                 (* only inside step-expr *)
          | "if" expr "then" expr "else" expr
          | BUILTIN "(" [ expr { "," expr } ] ")"
          | "(" expr ")"
          | "[" [ expr { "," expr } ] "]"
          | "{" [ key ":" expr { "," key ":" expr } ] "}" ;
key       = NAME | STRING ;

NUMBER    = INT [ "." DIGITS ] [ ("e"|"E") ["+"|"-"] [0-9]+ ] ;   (* 19.99, 1e18 *)
INT       = "0" | [1-9] [0-9]* ( "_" [0-9]+ )* ;   (* 1_000_000; no leading zeros *)
DIGITS    = [0-9]+ ( "_" [0-9]+ )* ;
STRING    = JSON string literal ;
NAME      = [A-Za-z_] [A-Za-z0-9_]* ;
comment   = "#" to end of line ;
```

Stage keywords are reserved only at the start of a stage. So `.map`, `.count`
and `{by: 1}` are ordinary field names and keys.

## 3. Expression semantics

`⟦e⟧(v, a)` evaluates `e` against the current record `v` and accumulator `a`. It returns
a value or raises an error **E**. All errors are fatal (see §5).

| Form | Result |
|---|---|
| `.` | `v` |
| `x.k`, `x["k"]` | object → value at `k`, or `null` if absent · `null` → `null` · otherwise **E** |
| `x[i]` (i an integer) | array → element `i` (negative counts from the end), `null` if out of range · `null` → `null` · otherwise **E** |
| `a ?? b` | `a` unless `a` is `null`, else `b` (b evaluated lazily) |
| `a and b`, `a or b`, `not a` | operands must be booleans (no truthiness), short-circuit, otherwise **E** |
| `a == b`, `a != b` | structural equality, any types; values of different types are unequal |
| `a < b` etc. | both numbers (exact numeric order) or both strings (codepoint order), otherwise **E** |
| `a + b` | 𝔻+𝔻 → exact sum · String+String → concatenation · otherwise **E** |
| `a - b`, `a * b`, `-a` | 𝔻 only, exact |
| `a / b` | the exact quotient if it has a finite decimal form (`1/8 = 0.125`). **E** if `b = 0` or there is none (`1/3`) |
| `a // b`, `a % b` | floor division (an integer) and floor modulo (`a = b·(a//b) + a%b`, sign of `a%b` follows `b`). Exact on decimals. **E** if `b = 0` |
| `if c then x else y` | `c` must be boolean |

Builtins (fixed arity; there are no user-defined functions):

| Builtin | Meaning |
|---|---|
| `int(x)` | integer-valued number → itself · String matching `-?(0\|[1-9][0-9]*)` or `0x[0-9a-fA-F]+` → its exact value · otherwise **E** (`int(1.5)` is an error) |
| `num(x)` | number → itself · String holding a JSON number or `0x…` hex → its exact value (`num("0.10")`) |
| `round(x, n)` | **explicit rounding** to `n` decimal places (n an integer, may be negative), half to even |
| `div(a, b, n)` | **explicit rounded division**: a/b rounded once to `n` places, half to even (`div(2, 3, 2) = 0.67`) |
| `shift(x, n)` | x · 10ⁿ exactly: moves the decimal point (`shift(.wei, -18)` = MON). n an integer within ±10000 |
| `str(x)` | number → plain decimal String · String → itself |
| `hex(x)` | integer ≥ 0 → `"0x…"` |
| `abs(x)` | number → \|x\| |
| `length(x)` | String/array/object → size |
| `keys(x)` | object → array of keys, in input order |
| `has(o, k)` | object, String → boolean |
| `type(x)` | `"null" "boolean" "number" "string" "array" "object"` |
| `test(s, "re")` | String → whether the regex (Python `re` syntax) matches anywhere in `s`. The pattern must be a **string literal**: it is compiled when the program is parsed, so a bad pattern is a parse error, and data can never supply a pattern |
| `split(s, sep)` | String, non-empty literal separator → array of strings |
| `join(a, sep)` | array of **strings**, String → String (numbers are not converted implicitly; use `str`) |
| `startswith(s, p)`, `endswith(s, p)` | String, String → boolean |
| `lower(s)`, `upper(s)` | String → String |
| `fromdate(s)` | ISO 8601 / RFC 3339 `YYYY-MM-DD` or `YYYY-MM-DD[Tt ]HH:MM[:SS[.fff…]]` **with** `Z`/`z` or `±HH:MM` (HH ≤ 23, MM ≤ 59), ASCII digits only → exact seconds since 1970-01-01T00:00:00Z. Fractional seconds stay exact (nanoseconds and beyond). A date-time without a timezone is **E**, never a guess |
| `todate(x)` | seconds → `YYYY-MM-DDTHH:MM:SS[.fff…]Z`, fraction kept exactly; years 0001–9999 |

Half to even ("banker's rounding") is the one rounding mode. A tie rounds to the even
digit: `round(2.345, 2) = 2.34` and `round(2.355, 2) = 2.36`.

**Exact division.** For a = A·10^ea and b = B·10^eb, a/b is a finite decimal iff the
reduced denominator of A/B has no prime factors other than 2 and 5. Its coefficient then
has at most digits(A) + k digits, where k ≤ log₂ B < 4·digits(B). Computing at precision
digits(A) + 4·digits(B) + 2 with `Inexact` trapped therefore returns the exact quotient
whenever one exists, and signals exactly when none does.

**Lemma (I1, closure).** `+ - * // % abs` map 𝔻ⁿ → 𝔻 exactly. `/` returns the exact
quotient or raises **E**. Decoding produces only exact elements of 𝔻. The only operations
that lose information are `round` and `div`, which the program must name. So every number
in every output is either the exact result of the program's arithmetic, or the result of
an explicit rounding the program asked for.

## 4. Stage semantics

A stream is a possibly infinite sequence `S = s₁ s₂ …`. Each stage denotes a
transformer `⟦st⟧ : S → S`. A program `st₁ |> … |> stₖ` denotes
`⟦stₖ⟧ ∘ … ∘ ⟦st₁⟧` applied to the input stream.

```
⟦filter(p)⟧(s·S) = s · ⟦filter(p)⟧(S)   if ⟦p⟧(s) = true
                 = ⟦filter(p)⟧(S)       if ⟦p⟧(s) = false
                 = E                    otherwise
⟦map(f)⟧(s·S)    = ⟦f⟧(s) · ⟦map(f)⟧(S)
⟦expand(f)⟧(s·S) = x₁ … xₙ · ⟦expand(f)⟧(S)   where ⟦f⟧(s) = [x₁ … xₙ], else E
⟦take(n)⟧(S)     = first min(n, |S|) elements of S
⟦·⟧(ε)           = ε    for filter, map, expand, take

acc   step with init        = one output: aₙ                where a₀ = ⟦init⟧(null),
                                                             aᵢ = ⟦step⟧(sᵢ, aᵢ₋₁)
scan  step with init        = outputs a₁ a₂ … aₙ            (running refinement)
acc   step with init by K   = one {"key": k, "value": a_k} per distinct key k,
                              in order of first appearance, after the stream ends
scan  step with init by K   = after each sᵢ: {"key": kᵢ, "value": a_{kᵢ}} for its group
```

Keys are grouped by the equality from §3. `acc` over an empty stream emits `a₀`.
Grouped `acc` over an empty stream emits nothing. `init` and `K` cannot refer to `$acc`.

**Sugar** (defined by desugaring):

```
sum(e)  ≡ acc $acc + e with 0              (e must be a number)
count   ≡ acc $acc + 1 with 0
min(e)  ≡ acc (if $acc == null or e < $acc then e else $acc) with null
max(e)  ≡ acc (if $acc == null or e > $acc then e else $acc) with null
```
`by K` carries over unchanged. For `min`/`max`, every value of `e` must be a number or a
string, otherwise **E**, wherever it appears in the stream. An empty stream gives `null`.

**Demand (I2, operational).** Evaluation is pull-based. A stage reads an input element
only when its consumer asks for the next output. It reads only as many as it needs to
produce that output:

- `filter`, `map`, `expand`, `scan` produce output *i* after reading a finite prefix that
  ends at the element that caused it. So results show up while input is still arriving.
- `take(n)` never asks for element n+1. `take(0)` asks for nothing.
  `take` therefore terminates on infinite streams.
- `acc` reads its whole input before it emits. This is the only blocking stage. Use
  `scan` for a progressive version.

**Memory (I2, space).** Between elements, a stage keeps only: `take` a counter, `acc`/`scan`
one accumulator (or one per distinct key when using `by`), the others nothing. No stage
stores stream elements. So peak memory is O(record + Σ accumulator sizes). A user *can*
write an accumulator that grows, e.g. `acc [$acc, .] with null`. That is explicit state,
and it is the only way to retain data.

## 5. Errors

Parse errors (bad syntax, `$acc` outside a step, chained comparisons, unknown names,
wrong arity, duplicate object keys) are reported before any input is read. Runtime
errors stop the run and report the input line number. Jelq never skips a bad record and
never substitutes a default. Output already emitted stays emitted, because the stream
is progressive. CLI exit codes: 0 ok, 1 runtime error, 2 parse or usage error. If the
reader of the output goes away (`jelq … | head`), Jelq stops quietly with status 0.

**Fail-closed guarantee.** For any program and any input, the interpreter either completes
or raises a Jelq error with a message. A raw host-language exception is a bug. This is
checked by `tests/fuzz.py` and by `tests/test_audit.py`. The edges that once leaked are
covered by name:
- expressions nested more than 64 levels deep are a parse error;
- values nested deeper than the host can recurse are a runtime error;
- a program of more than 5,000 stages is a parse error;
- running out of memory is reported, not dumped.

**Text.** Input, program files and the program argument are UTF-8, decoded strictly whatever the locale says.
Invalid UTF-8 is **E** and names the line. A lone surrogate written as a JSON escape
(`"\ud800"`) is valid JSON. It is kept, and printed back as the same escape. Output is
always valid UTF-8.

## 5b. Resource use

Jelq bounds what **data** can make it do. A number in exponent notation is limited to
10^±10000. Each arithmetic step adds at most the digits of its operands. Memory is
O(record + accumulator state). The work per record is therefore bounded by the size of
the record and the program.

A **program** can still ask for unbounded work. `acc $acc * $acc with 3` squares its
accumulator on every record, so the digit count doubles each time. A regex literal with
nested quantifiers, like `"(a+)+$"`, can backtrack exponentially on hostile text. These
are properties of the program, like an infinite loop in any language. If you run
programs you did not write, run them under OS limits, e.g.
`timeout 60 sh -c 'ulimit -v 2000000; jelq …'`.

## 6. Deliberately excluded

Binary floats · implicit rounding or rounding modes other than half-even · user
functions, variables (except `$acc`), recursion, loops · sort, unique, distinct,
slurp, or any operation that needs the whole stream · string formatting · local time
zones and calendars · array concatenation · an exponentiation operator (repeated
squaring is still possible through `acc`; see §5b).
