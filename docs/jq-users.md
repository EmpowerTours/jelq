# Jelq for jq users

Every pair below was run through jq 1.8.2 and Jelq on the same input. The "same" rows
gave identical results (on small numbers, where jq is exact too). The last three rows
differ on purpose, as described.

| Task | jq | Jelq |
|---|---|---|
| field | `.id` | `.id` |
| keep matching records | `select(.v > 1)` | `filter(.v > 1)` |
| build an object | `{id, v}` | `{id: .id, v: .v}` |
| one output per array element | `.items[]` | `expand(.items)` |
| sum over the stream | `jq -n 'reduce inputs as $x (0; . + $x.v)'` | `sum(.v)` |
| sum per key | `jq -n 'reduce inputs as $x ({}; .[$x.k] += $x.v)'` | `sum(.v) by .k` (one `{"key","value"}` per group) |
| count records | `jq -n '[inputs] \| length'` (holds every record in memory) | `count` (streams) |
| first n | `jq -n 'limit(2; inputs)'` | `take(2)` |
| running total | `jq -n 'foreach inputs as $x (0; . + $x.v)'` | `scan $acc + .v with 0` |
| string → number | `.n \| tonumber` | `num(.n)` (exact; `int(.n)` for integers and `0x…` hex) |
| number → string | `.v \| tostring` | `str(.v)` |
| regex match | `.s \| test("re")` | `test(.s, "re")` (the pattern must be a string literal) |
| split / join | `.s \| split(",") \| join("-")` | `join(split(.s, ","), "-")` |
| lowercase | `.s \| ascii_downcase` | `lower(.s)` |
| ISO date → seconds | `.t \| fromdateiso8601` | `fromdate(.t)` (also keeps fractional seconds exactly) |
| seconds → ISO date | `todateiso8601` | `todate(.)` |
| conditional | `if c then a else b end` | `if c then a else b` (no `end`) |
| length | `.items \| length` | `length(.items)` |
| key present | `has("f")` | `has(., "f")` |
| floor division | `.v / 2 \| floor` (a float for large values) | `.v // 2` (exact) |

## Deliberate differences

| | jq | Jelq | Why |
|---|---|---|---|
| `-7 % 2` | `-1` (truncates) | `1` (floors, like Python) | `a == b*(a//b) + a%b` always holds |
| default value | `.f // "x"` replaces `null` **and `false`** | `.f ?? "x"` replaces only `null` | `false` is data. In Jelq, `//` means floor division |
| `keys` | sorted | input order | Keeps the record's own field order |

## Other things to know

- **Numbers are exact decimals.** `0.1 + 0.2` is `0.3`. `1 / 3` is an error: round
  explicitly with `div(1, 3, 2)`.
- **No truthiness.** `select(.x)` works in jq for any non-null, non-false `.x`. Jelq's
  `filter` needs a real boolean: `filter(.x != null)`.
- **Builtins take their subject explicitly**: `test(.s, "re")`, not `.s | test("re")`.
  `|>` joins stages; there is no `|` inside expressions.
- **Everything streams.** There is no `[inputs]`, `sort`, `group_by` or `unique`, because
  each of those needs the whole input in memory. Grouping with `by` keeps one accumulator
  per key.
- **Errors stop the run** and name the input line. Nothing is skipped silently.
- **Live pipes:** jq buffers its output unless you pass `--unbuffered`. Jelq writes each
  result immediately.
