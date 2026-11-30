# Examples

Synthetic data in this folder (no real wallets). Every output below is checked by
`tests/test_jelq.py::test_examples` against answers computed independently with Python
`int`/`fractions.Fraction`, so this page cannot drift from what Jelq actually prints.

## Wei received per address (successful transfers only)

```sh
jelq 'filter(.status == "ok") |> sum(int(.value)) by .to' examples/transfers.ndjson
```
```json
{"key":"0x00000000000000000000000000000000000a11ce","value":17218350805672580602758}
{"key":"0x0000000000000000000000000000000000000ca7","value":11163075179007162124881}
{"key":"0x0000000000000000000000000000000000000b0b","value":5665550155293008406979}
```

## The same totals in MON, exact to the wei

```sh
jelq 'filter(.status == "ok") |> sum(int(.value)) by .to |> map({to: .key, mon: .value / 1e18})' examples/transfers.ndjson
```
```json
{"to":"0x00000000000000000000000000000000000a11ce","mon":17218.350805672580602758}
{"to":"0x0000000000000000000000000000000000000ca7","mon":11163.075179007162124881}
{"to":"0x0000000000000000000000000000000000000b0b","mon":5665.550155293008406979}
```

## Revenue per product from decimal prices

```sh
jelq 'sum(.price * .qty) by .sku' examples/orders.ndjson
```
```json
{"key":"cap","value":21040.98}
{"key":"tee","value":4960.59}
{"key":"mug","value":79.75}
```

## Total revenue as integer cents

```sh
jelq 'sum(.price * .qty) |> map(int(. * 100))' examples/orders.ndjson
```
```json
2608132
```

## Average order value, rounded to cents only here (half to even)

```sh
jelq 'acc {n: $acc.n + 1, sum: $acc.sum + .price * .qty} with {n: 0, sum: 0} |> map(div(.sum, .n, 2))' examples/orders.ndjson
```
```json
2608.13
```

## Orders placed on or after Nov 15 (UTC)

```sh
jelq 'filter(fromdate(.at) >= fromdate("2026-11-15T00:00:00Z")) |> map(.id)' examples/orders.ndjson
```
```json
"ord-5"
"ord-6"
"ord-7"
"ord-8"
"ord-9"
```

## Payout-related log lines with exact millisecond timestamps

```sh
jelq 'filter(test(lower(.msg), "payout")) |> map({at: fromdate(.ts), level: .level})' examples/events.ndjson
```
```json
{"at":1796034524.082,"level":"info"}
{"at":1796034936.198,"level":"error"}
{"at":1796035332.364,"level":"warn"}
```

## Running quantity total, first three refinements

```sh
jelq 'scan $acc + .qty with 0 |> take(3)' examples/orders.ndjson
```
```json
8
10
13
```
