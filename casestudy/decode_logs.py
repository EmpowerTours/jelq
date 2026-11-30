"""Decode raw ERC-4626 Deposit logs (eth_getLogs JSON lines) into flat NDJSON records."""

import json
import sys

for line in sys.stdin:
    l = json.loads(line)
    d = l["data"][2:]
    if len(d) != 128 or len(l["topics"]) != 3:
        continue  # not the ERC-4626 layout (2 indexed addresses + 2 uint256)
    print(
        json.dumps(
            {
                "vault": l["address"].lower(),
                "block": int(l["blockNumber"], 16),
                "tx": l["transactionHash"],
                "owner": "0x" + l["topics"][2][-40:],
                "assets": int(d[:64], 16),
                "shares": int(d[64:], 16),
            }
        )
    )
