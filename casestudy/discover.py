"""Scan recent Monad blocks for ERC-4626 Deposit events from any contract; save raw logs."""

import collections
import json
import sys

import rpc

OUT = sys.argv[1]
BLOCKS = int(sys.argv[2]) if len(sys.argv) > 2 else 10_000_000
SPAN = 19_000
head = int(rpc.call("eth_blockNumber", []), 16)
counts = collections.Counter()
with open(OUT, "w") as f:
    hi = head
    while hi > head - BLOCKS:
        lo = max(hi - SPAN + 1, head - BLOCKS + 1)
        for l in rpc.logs(lo, hi, [rpc.DEPOSIT_TOPIC]):
            f.write(json.dumps(l) + "\n")
            counts[l["address"].lower()] += 1
        hi = lo - 1
print(f"head {head}, scanned {BLOCKS} blocks: {sum(counts.values())} Deposit logs from {len(counts)} contracts")
for a, n in counts.most_common(20):
    print(f"  {a}  {n}")
