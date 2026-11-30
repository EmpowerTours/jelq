#!/usr/bin/env bash
# Fetch the pinned comparison binaries into bench/bin/. Requires gh (GitHub CLI).
set -euo pipefail
B="$(cd "$(dirname "$0")" && pwd)/bin"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$B"; cd "$T"

gh release download jq-1.8.2 -R jqlang/jq -p jq-linux-amd64 -p sha256sum.txt
grep ' jq-linux-amd64$' sha256sum.txt | sha256sum -c -
install -m 755 jq-linux-amd64 "$B/jq-1.8.2"

gh release download v0.12.20 -R itchyny/gojq -p 'gojq_v0.12.20_linux_amd64.tar.gz'
tar -xzf gojq_v0.12.20_linux_amd64.tar.gz
install -m 755 gojq_v0.12.20_linux_amd64/gojq "$B/gojq-0.12.20"

gh release download v3.2.0 -R 01mf02/jaq -p jaq-x86_64-unknown-linux-gnu
install -m 755 jaq-x86_64-unknown-linux-gnu "$B/jaq-3.2.0"

# jq 1.7 = the distro package (apt install jq on Ubuntu 24.04)
ln -sf "$(command -v jq)" "$B/jq-1.7"
"$B/jq-1.7" --version | grep -qx 'jq-1.7' || echo "warning: system jq is not 1.7" >&2
for t in "$B"/*; do echo "$(basename "$t"): $("$t" --version 2>&1 | head -1)"; done
