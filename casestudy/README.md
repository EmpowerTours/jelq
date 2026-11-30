# Case study: rounding in real ERC-4626 vaults on Monad

This case study asks: **can Jelq reproduce a vault's share accounting exactly from public
chain data, and does it find anything the usual tools miss?** It runs on real Monad
mainnet data (chain 143), validated against the chain itself, not on synthetic data.

## Data

| | |
|---|---|
| Discovery scan | every ERC-4626 `Deposit` event in blocks 116,824,179–126,824,135 (2026-10-26 → 2026-11-30): **896,050 deposits from 2,755 contracts** |
| Pricing dataset | the latest 300 deposits from each of 7 high-volume vaults (2,100 deposits, blocks 126,752,634–126,824,135, 2026-11-30 15:12–21:12 UTC). Each record carries the vault's pricing state at the block **before** the deposit, read by archive `eth_call`. Snapshot: [`data/deposits-2026-11-30.ndjson`](data/deposits-2026-11-30.ndjson) |
| RPC | `https://rpc2.monad.xyz` (archive state; log queries up to ~19.8k blocks) |

**Which formula each vault uses was identified from the chain, not assumed.** Every
vault reduces to `shares = floor(assets × N / D)`. [`build_dataset.py`](build_dataset.py)
keeps a candidate formula only if it reproduces the contract's own `convertToShares()`
exactly on five probe amounts:

| Vaults | Formula | N / D |
|---|---|---|
| wNVDAx, wSKHYx, wMUx, wQQQx, wSPYx (tokenized-stock wrappers) | stored exchange rate | 10¹⁸ / `convertToAssets(10¹⁸)` |
| steakMUSD (stablecoin yield vault) | OpenZeppelin, virtual offset 10¹² | `totalSupply + 10¹²` / `totalAssets + 1` |
| wEWYx | Solmate | `totalSupply` / `totalAssets` |

AugustUSDCv2 matched neither formula, so it is excluded rather than guessed.

## Results

**1. No vault-inflation victims.** Of all 896,050 deposits over 35 days, **0** received
zero shares for a non-zero deposit. Jelq scanned them in 6.0 s with a 15.7 MB peak
(`filter(.assets > 0 and .shares == 0) |> count by .vault`).

**2. Jelq reproduces the chain's minting exactly, and the reproduction found something.**
[`programs/1-reproduce-minting.jelq`](programs/1-reproduce-minting.jelq):

| Vault | Rounded down (ERC-4626 recommendation) | Rounded **up** (favors depositor) | Neither |
|---|---|---|---|
| wNVDAx, wSKHYx, wMUx, wQQQx, wSPYx | 0 | **1,500 / 1,500** | 0 |
| steakMUSD | 272 | 0 | 28 |
| wEWYx | 300 | 0 | 0 |

- **The five rate-based wrappers round every deposit up.** The ERC-4626 text says that
  when "calculating how many shares to issue to a user for a certain amount of the
  underlying tokens they provide … it should round _down_", because "it is considered most
  secure to favor the Vault itself". This is a deviation from a **should**, not a
  violation of a MUST: the standard explicitly allows `deposit` to mint more than
  `previewDeposit` predicts.
- Rounding to nearest is ruled out: 762 of these deposits had a fractional part below 0.5
  and were still rounded up.
- "Ceiling" and "always +1" can't be told apart: none of the 1,500 divisions came out exact.
- **The 28 steakMUSD cases are explained.** Each deposit's block is 1 s later than the
  previous block, and each minted 3–6 × 10⁻¹² fewer shares than predicted. That is the
  vault's timestamp-based interest accrual between the state we read and the deposit.

**3. How much value rounding moved: exact, and negligible.** Value moved =
(shares × D − assets × N) / N, computed per deposit by
[`programs/2-value-transfer.jelq`](programs/2-value-transfer.jelq) and totalled per vault
by [`programs/3-per-vault.jelq`](programs/3-per-vault.jelq):

| Vault | Deposits | Net to depositors (base units) | Per deposit | In tokens |
|---|---|---|---|---|
| wNVDAx | 300 | +179.111358458850890 | 0.0023 … 0.9914 | 1.8 × 10⁻¹⁶ |
| wQQQx | 300 | +155.9674200578286344 | 0.0117 … 0.9999 | 1.6 × 10⁻¹⁶ |
| wSPYx | 300 | +157.744822071917508 | 0.0019 … 0.9973 | 1.6 × 10⁻¹⁶ |
| wMUx | 300 | +137.0185782375515054 | 0.0007 … 0.9806 | 1.4 × 10⁻¹⁶ |
| wSKHYx | 300 | +85.9550541168510672 | 0.0055 … 0.9824 | 8.6 × 10⁻¹⁷ |
| steakMUSD | 272 | −0.000000000281416647 | ≈ −10⁻¹² each | ≈ −2.8 × 10⁻¹⁶ |
| wEWYx | 300 | 0 | 0 | 0 |

**Every rate-vault deposit gains strictly between 0 and 1 base unit, exactly as rounding up
predicts.** That is less than one wei-equivalent per deposit: far below gas, so it is not
exploitable at these share prices. A rate far below 10¹⁸ would change that, because a
1-unit deposit could then mint several units' worth of shares. That's something to watch
in the code, not a loss today.

The rate-vault totals match an independent `fractions.Fraction` computation **digit for
digit**. Supply-based vaults have no exact decimal answer (N is arbitrary). Jelq rounds
those explicitly to 10⁻¹⁸ of a base unit and marks them `"exact": false`. The total
differs from the exact rational by 6 × 10⁻¹⁸, as declared.

## Same analysis, other tools

Each tool gets its best idiom, scored against the exact oracle (reproduce with the
command below):

| Tool | Rounding direction classified correctly (of 2,100) | Per-vault totals |
|---|---|---|
| jq 1.7 / 1.8.2 | 633 (70% wrong) | wrong by up to **868%** |
| jaq 3.2.0 | 607 | relative error 1.5 × 10⁻¹⁵ |
| gojq 0.12.20 | 2,100 (only with its README's exact-division idiom `($p - $p % $d) / $d`) | relative error 1.5 × 10⁻¹⁵ |
| **Jelq** | **2,100** | **exact** |

## What this shows, and what it doesn't

- **Shows:** from public data alone, Jelq reproduced the contract's own accounting for
  every deposit with consistent state (100% of 2,072). That reproduction surfaced the
  rounding direction of five live vaults: something jq gets wrong 70% of the time, and
  that no float-based tool can measure exactly.
- **Doesn't show:** a loss of money. On these vaults, rounding moves fractions of a wei.
  The honest headline is that the vaults are **healthy**, and that Jelq can **prove it
  exactly**.
- **Limits:** 300 recent deposits per vault, 7 vaults. Pricing state comes from the end of
  the previous block, so same-block activity and timestamp accrual show up as "neither"
  (28 cases) instead of being modeled.

## Reproduce

```sh
cd casestudy
python3 discover.py logs.ndjson 10000000              # ~500 eth_getLogs calls
python3 build_dataset.py logs.ndjson VAULT,VAULT,... deposits.ndjson 300
python3 ../jelq.py -f programs/1-reproduce-minting.jelq data/deposits-2026-11-30.ndjson
python3 ../jelq.py -f programs/3-per-vault.jelq data/deposits-2026-11-30.ndjson
```
