### A. Exact answer is an integer

| Task | jelq | jq-1.7 | jq-1.8.2 | gojq-0.12.20 | jaq-3.2.0 |
|---|---|---|---|---|---|
| passthrough 2^53+1 | ✅ exact | ✅ exact | ✅ exact | ✅ exact | ✅ exact |
| compare 2^53+1 > 2^53 | ✅ exact | ✅ exact | ✅ exact | ✅ exact | ✅ exact |
| equality of neighbouring IDs | ✅ exact | ✅ exact | ✅ exact | ✅ exact | ✅ exact |
| add 1 to 2^53+1 | ✅ exact | ❌ **wrong** | ❌ **wrong** | ✅ exact | ✅ exact |
| streamed sum of 3 x (10^18+1) wei | ✅ exact | ❌ **wrong** | ❌ **wrong** | ✅ exact | ✅ exact |
| uint256 max - 1 | ✅ exact | ❌ **wrong** | ❌ **wrong** | ✅ exact | ✅ exact |
| (10^20+7) * (10^20+9) | ✅ exact | ❌ **wrong** | ❌ **wrong** | ✅ exact | ✅ exact |
| 10^30 mod 7 | ✅ exact | ❌ **wrong** | ❌ **wrong** | ✅ exact | ✅ exact |
| floor(10^30 / 3) | ✅ exact | ❌ **wrong** | ❌ **wrong** | ✅ exact | ❌ **wrong** |
| negate -(2^63+1) | ✅ exact | ❌ **wrong** | ✅ exact | ✅ exact | ✅ exact |
| decimal string -> number + 1 | ✅ exact | ❌ **wrong** | ❌ **wrong** | ✅ exact | ✅ exact |
| number -> string | ✅ exact | ✅ exact | ✅ exact | ✅ exact | ✅ exact |
| grouped sum by account | ✅ exact | ❌ **wrong** | ❌ **wrong** | ✅ exact | ✅ exact |
| hex wei string -> number | ✅ exact | ❌ **wrong** | ❌ **wrong** | ✅ exact | ✅ exact |
| 5000-digit integer + 1 | ✅ exact | ❌ **wrong** | ❌ **wrong** | ✅ exact | ✅ exact |

### B. Decimal amounts (expected values from fractions.Fraction)

| Task | jelq | jq-1.7 | jq-1.8.2 | gojq-0.12.20 | jaq-3.2.0 |
|---|---|---|---|---|---|
| average of 10^18+1 and 10^18+2 | ✅ exact | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** |
| sum of 0.1 + 0.2 (decimal dollars) | ✅ exact | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** |
| 1e+21 + 1 (JavaScript JSON.stringify output) | ✅ exact | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** |
| sum of ten 0.1 payments | ✅ exact | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** |
| 19.99 x 3 | ✅ exact | ✅ exact | ✅ exact | ✅ exact | ✅ exact |
| 0.07 x 100 (dollars -> cents) | ✅ exact | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** |
| 123456789012345678.91 + 0.01 | ✅ exact | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** |
| "0.10" string price x 3 | ✅ exact | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** | ❌ **wrong** |
| 1 / 3 (no exact decimal exists) | ✅ refused | ≈ approximated | ≈ approximated | ≈ approximated | ≈ approximated |

### Totals for table A

| Tool | correct | loud error | silently wrong / approximated | n/a |
|---|---|---|---|---|
| jelq | 15 | 0 | 0 | 0 |
| jq-1.7 | 4 | 0 | 11 | 0 |
| jq-1.8.2 | 5 | 0 | 10 | 0 |
| gojq-0.12.20 | 15 | 0 | 0 | 0 |
| jaq-3.2.0 | 14 | 0 | 1 | 0 |

### Totals for table B

| Tool | correct | loud error | silently wrong / approximated | n/a |
|---|---|---|---|---|
| jelq | 9 | 0 | 0 | 0 |
| jq-1.7 | 1 | 0 | 8 | 0 |
| jq-1.8.2 | 1 | 0 | 8 | 0 |
| gojq-0.12.20 | 1 | 0 | 8 | 0 |
| jaq-3.2.0 | 1 | 0 | 8 | 0 |

### Wrong and error outputs

- **add 1 to 2^53+1** / jq-1.7 `.a + 1` → WRONG: got 9007199254740992
- **add 1 to 2^53+1** / jq-1.8.2 `.a + 1` → WRONG: got 9007199254740992
- **streamed sum of 3 x (10^18+1) wei** / jq-1.7 `reduce inputs as $x (0; . + $x.v)` → WRONG: got 3e+18
- **streamed sum of 3 x (10^18+1) wei** / jq-1.8.2 `reduce inputs as $x (0; . + $x.v)` → WRONG: got 3e+18
- **uint256 max - 1** / jq-1.7 `.v - 1` → WRONG: got 1.157920892373162e+77
- **uint256 max - 1** / jq-1.8.2 `.v - 1` → WRONG: got 1.157920892373162e+77
- **(10^20+7) * (10^20+9)** / jq-1.7 `.a * .b` → WRONG: got 1e+40
- **(10^20+7) * (10^20+9)** / jq-1.8.2 `.a * .b` → WRONG: got 1e+40
- **10^30 mod 7** / jq-1.7 `.a % 7` → WRONG: got 0
- **10^30 mod 7** / jq-1.8.2 `.a % 7` → WRONG: got 0
- **floor(10^30 / 3)** / jq-1.7 `.a / 3 | floor` → WRONG: got 333333333333333300000000000000
- **floor(10^30 / 3)** / jq-1.8.2 `.a / 3 | floor` → WRONG: got 333333333333333300000000000000
- **floor(10^30 / 3)** / jaq-3.2.0 `.a / 3 | floor` → WRONG: got 333333333333333316505293553664
- **negate -(2^63+1)** / jq-1.7 `(-.a)` → WRONG: got -9223372036854776000
- **decimal string -> number + 1** / jq-1.7 `.v | tonumber + 1` → WRONG: got 1e+24
- **decimal string -> number + 1** / jq-1.8.2 `.v | tonumber + 1` → WRONG: got 1e+24
- **grouped sum by account** / jq-1.7 `reduce inputs as $x ({}; .[$x.k] += $x.v)` → WRONG: got {"a":2e+24,"b":1}
- **grouped sum by account** / jq-1.8.2 `reduce inputs as $x ({}; .[$x.k] += $x.v)` → WRONG: got {"a":2e+24,"b":1}
- **hex wei string -> number** / jq-1.7 `.v[2:] | explode | reduce .[] as $c (0; . * 16 + (if $c >= 97 then $c - 87 elif $c >= 65 then $c - 55 else $c - 48 end))` → WRONG: got 1.157920892373162e+77
- **hex wei string -> number** / jq-1.8.2 `.v[2:] | explode | reduce .[] as $c (0; . * 16 + (if $c >= 97 then $c - 87 elif $c >= 65 then $c - 55 else $c - 48 end))` → WRONG: got 1.157920892373162e+77
- **5000-digit integer + 1** / jq-1.7 `.v + 1` → WRONG: got 1.7976931348623157e+308
- **5000-digit integer + 1** / jq-1.8.2 `.v + 1` → WRONG: got 1.7976931348623157e+308
- **average of 10^18+1 and 10^18+2** / jq-1.7 `reduce inputs as $x (0; . + $x.v) / 2` → WRONG: got 1e+18
- **average of 10^18+1 and 10^18+2** / jq-1.8.2 `reduce inputs as $x (0; . + $x.v) / 2` → WRONG: got 1e+18
- **average of 10^18+1 and 10^18+2** / gojq-0.12.20 `reduce inputs as $x (0; . + $x.v) / 2` → WRONG: got 1000000000000000000
- **average of 10^18+1 and 10^18+2** / jaq-3.2.0 `reduce inputs as $x (0; . + $x.v) / 2` → WRONG: got 1e18
- **sum of 0.1 + 0.2 (decimal dollars)** / jq-1.7 `reduce inputs as $x (0; . + $x.v)` → WRONG: got 0.30000000000000004
- **sum of 0.1 + 0.2 (decimal dollars)** / jq-1.8.2 `reduce inputs as $x (0; . + $x.v)` → WRONG: got 0.30000000000000004
- **sum of 0.1 + 0.2 (decimal dollars)** / gojq-0.12.20 `reduce inputs as $x (0; . + $x.v)` → WRONG: got 0.30000000000000004
- **sum of 0.1 + 0.2 (decimal dollars)** / jaq-3.2.0 `reduce inputs as $x (0; . + $x.v)` → WRONG: got 0.30000000000000004
- **1e+21 + 1 (JavaScript JSON.stringify output)** / jq-1.7 `.v + 1` → WRONG: got 1e+21
- **1e+21 + 1 (JavaScript JSON.stringify output)** / jq-1.8.2 `.v + 1` → WRONG: got 1e+21
- **1e+21 + 1 (JavaScript JSON.stringify output)** / gojq-0.12.20 `.v + 1` → WRONG: got 1e+21
- **1e+21 + 1 (JavaScript JSON.stringify output)** / jaq-3.2.0 `.v + 1` → WRONG: got 1e21
- **sum of ten 0.1 payments** / jq-1.7 `reduce inputs as $x (0; . + $x.v)` → WRONG: got 0.9999999999999999
- **sum of ten 0.1 payments** / jq-1.8.2 `reduce inputs as $x (0; . + $x.v)` → WRONG: got 0.9999999999999999
- **sum of ten 0.1 payments** / gojq-0.12.20 `reduce inputs as $x (0; . + $x.v)` → WRONG: got 0.9999999999999999
- **sum of ten 0.1 payments** / jaq-3.2.0 `reduce inputs as $x (0; . + $x.v)` → WRONG: got 0.9999999999999999
- **0.07 x 100 (dollars -> cents)** / jq-1.7 `.v * 100` → WRONG: got 7.000000000000001
- **0.07 x 100 (dollars -> cents)** / jq-1.8.2 `.v * 100` → WRONG: got 7.000000000000001
- **0.07 x 100 (dollars -> cents)** / gojq-0.12.20 `.v * 100` → WRONG: got 7.000000000000001
- **0.07 x 100 (dollars -> cents)** / jaq-3.2.0 `.v * 100` → WRONG: got 7.000000000000001
- **123456789012345678.91 + 0.01** / jq-1.7 `.v + 0.01` → WRONG: got 123456789012345680
- **123456789012345678.91 + 0.01** / jq-1.8.2 `.v + 0.01` → WRONG: got 123456789012345680
- **123456789012345678.91 + 0.01** / gojq-0.12.20 `.v + 0.01` → WRONG: got 123456789012345680
- **123456789012345678.91 + 0.01** / jaq-3.2.0 `.v + 0.01` → WRONG: got 1.2345678901234568e17
- **"0.10" string price x 3** / jq-1.7 `.p | tonumber * 3` → WRONG: got 0.30000000000000004
- **"0.10" string price x 3** / jq-1.8.2 `.p | tonumber * 3` → WRONG: got 0.30000000000000004
- **"0.10" string price x 3** / gojq-0.12.20 `.p | tonumber * 3` → WRONG: got 0.30000000000000004
- **"0.10" string price x 3** / jaq-3.2.0 `.p | tonumber * 3` → WRONG: got 0.30000000000000004
- **1 / 3 (no exact decimal exists)** / jq-1.7 `.a / .b` → APPROX: got 0.3333333333333333
- **1 / 3 (no exact decimal exists)** / jq-1.8.2 `.a / .b` → APPROX: got 0.3333333333333333
- **1 / 3 (no exact decimal exists)** / gojq-0.12.20 `.a / .b` → APPROX: got 0.3333333333333333
- **1 / 3 (no exact decimal exists)** / jaq-3.2.0 `.a / .b` → APPROX: got 0.3333333333333333
