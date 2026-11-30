#!/usr/bin/env python3
"""Build a real-data NDJSON dataset of ERC-4626 deposits on Monad (chain 143).

For each deposit: the event's assets/shares, plus the vault's totalAssets() and
totalSupply() at the block *before* the deposit (archive eth_call), plus the
vault's share formula, identified from the chain itself:

    shares = floor(assets * (totalSupply + V) / (totalAssets + W))

  - Solmate style:            V = 0,     W = 0
  - OpenZeppelin >= 4.9 / 5:  V = 10**d, W = 1   (d = _decimalsOffset(), often 0)

The variant is chosen by asking the contract's own convertToShares() for huge
probe amounts and keeping the (V, W) that reproduces every answer exactly.
No Jelq here: this script only fetches. The analysis is done in Jelq.

Formulas supported (see identify_formula): supply-based and stored-rate.

Usage: build_dataset.py DEPOSIT_LOGS.ndjson VAULT[,VAULT...] OUT.ndjson [MAX_PER_VAULT]
"""

from __future__ import annotations

import json
import sys

import rpc

C2A = "0x07a2d13a"  # convertToAssets(uint256)
SEL = {
    "asset": "0x38d52e0f",
    "totalAssets": "0x01e1d114",
    "totalSupply": "0x18160ddd",
    "decimals": "0x313ce567",
    "symbol": "0x95d89b41",
    "convertToShares": "0xc6e6f592",
}


def u256(hexdata: str) -> int:
    return int(hexdata, 16) if hexdata not in ("0x", "") else 0


def read_u256(vault: str, sel: str, block: int | str) -> int:
    return u256(rpc.eth_call(vault, sel, block))


def symbol(addr: str) -> str:
    try:
        raw = bytes.fromhex(rpc.eth_call(addr, SEL["symbol"])[2:])
        if len(raw) >= 96:  # ABI string
            n = int.from_bytes(raw[32:64], "big")
            return raw[64 : 64 + n].decode("utf-8", "replace")
        return raw.rstrip(b"\0").decode("utf-8", "replace")  # bytes32 style
    except Exception:  # noqa: BLE001 - symbol is cosmetic
        return "?"


def identify_formula(vault: str, block: int) -> tuple | None:
    """The vault's share formula, identified from its own convertToShares() answers.

    ("supply", V, W): shares = floor(x * (totalSupply + V) / (totalAssets + W))  (Solmate / OpenZeppelin)
    ("rate",):        shares = floor(x * 10**18 / convertToAssets(10**18))       (stored exchange rate)
    None if neither reproduces every probe exactly.
    """
    s, a = read_u256(vault, SEL["totalSupply"], block), read_u256(vault, SEL["totalAssets"], block)
    probes = [10**18, 123456789, 10**30 + 7, 10**33 + 12345, 3 * 10**35 + 1]
    answers = [read_u256(vault, SEL["convertToShares"] + f"{x:064x}", block) for x in probes]
    for v, w in [(0, 0)] + [(10**d, 1) for d in range(19)]:
        if a + w and all(x * (s + v) // (a + w) == ans for x, ans in zip(probes, answers)):
            return ("supply", v, w)
    rate = read_u256(vault, C2A + f"{10**18:064x}", block)
    if rate and all(x * 10**18 // rate == ans for x, ans in zip(probes, answers)):
        return ("rate",)
    return None


def price_terms(vault: str, formula: tuple, block: int) -> tuple[int, int]:
    """(N, D) with shares = floor(assets * N / D), read at `block`."""
    if formula[0] == "rate":
        return 10**18, read_u256(vault, C2A + f"{10**18:064x}", block)
    _, v, w = formula
    return read_u256(vault, SEL["totalSupply"], block) + v, read_u256(vault, SEL["totalAssets"], block) + w


def main() -> None:
    logs_path, vaults_arg, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
    max_per = int(sys.argv[4]) if len(sys.argv) > 4 else 400
    vaults = [v.lower() for v in vaults_arg.split(",")]
    by_vault: dict[str, list[dict]] = {v: [] for v in vaults}
    with open(logs_path) as f:
        for line in f:
            log = json.loads(line)
            if log["address"].lower() in by_vault and not log.get("removed"):
                by_vault[log["address"].lower()].append(log)
    head = int(rpc.call("eth_blockNumber", []), 16)
    with open(out_path, "w") as out:
        for vault, logs in by_vault.items():
            logs.sort(key=lambda l: (int(l["blockNumber"], 16), int(l["logIndex"], 16)))
            logs = logs[-max_per:]
            formula = identify_formula(vault, head)
            asset = "0x" + rpc.eth_call(vault, SEL["asset"])[-40:]
            meta = {
                "vault": vault,
                "vault_symbol": symbol(vault),
                "asset": asset,
                "asset_symbol": symbol(asset),
                "asset_decimals": read_u256(asset, SEL["decimals"], "latest"),
            }
            print(
                f"{vault} {meta['vault_symbol']} ({meta['asset_symbol']}): {len(logs)} deposits, formula {formula}",
                flush=True,
            )
            if formula is None:
                print("  skipped: no (V, W) reproduces convertToShares exactly", flush=True)
                continue
            for log in logs:
                b = int(log["blockNumber"], 16)
                data = log["data"][2:]
                rec = {
                    **meta,
                    "block": b,
                    "tx": log["transactionHash"],
                    "log_index": int(log["logIndex"], 16),
                    "assets": int(data[0:64], 16),
                    "shares": int(data[64:128], 16),
                    "formula": formula[0],
                }
                # Pricing state at the end of the previous block: shares = floor(assets * N / D).
                rec["N"], rec["D"] = price_terms(vault, formula, b - 1)
                out.write(json.dumps(rec) + "\n")
    print("wrote", out_path)


if __name__ == "__main__":
    main()
