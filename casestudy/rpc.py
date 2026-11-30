"""Minimal JSON-RPC client for Monad (stdlib only): retries, gentle rate limit."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

RPC = "https://rpc2.monad.xyz"  # archive state + getLogs up to ~19.8k blocks (re-measured 2026-11-30)
DEPOSIT_TOPIC = "0xdcbc1c05240f31ff3ad067ef1ee35ce4997762752e3a095284754544f4c709d7"  # ERC-4626 Deposit
_last = 0.0


def call(method: str, params: list[Any], rpc: str = RPC, tries: int = 5) -> Any:
    global _last
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for attempt in range(tries):
        wait = 0.08 - (time.monotonic() - _last)  # <= ~12 req/s, far below the measured limits
        if wait > 0:
            time.sleep(wait)
        _last = time.monotonic()
        req = urllib.request.Request(rpc, body, {"Content-Type": "application/json", "User-Agent": "jsonrpc-client"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                out = json.loads(r.read())
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == tries - 1:
                raise RuntimeError(f"{method} failed: {e}") from None
            time.sleep(2**attempt)
            continue
        if "error" in out:
            if attempt == tries - 1:
                raise RuntimeError(f"{method} error: {out['error']}")
            time.sleep(2**attempt)
            continue
        return out["result"]
    raise RuntimeError("unreachable")


def eth_call(to: str, data: str, block: int | str = "latest") -> str:
    tag = hex(block) if isinstance(block, int) else block
    return call("eth_call", [{"to": to, "data": data}, tag])


def logs(from_block: int, to_block: int, topics: list[Any], address: str | None = None) -> list[dict[str, Any]]:
    f: dict[str, Any] = {"fromBlock": hex(from_block), "toBlock": hex(to_block), "topics": topics}
    if address:
        f["address"] = address
    return call("eth_getLogs", [f])
