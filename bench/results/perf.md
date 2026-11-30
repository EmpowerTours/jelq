1,000,000 records, 132 MB, Intel(R) Core(TM) i7-10510U CPU @ 1.80GHz, 4 threads, median of 3 runs.

| Program | Tool | Time | Records/s | Peak RSS | Output |
|---|---|---|---|---|---|
| filter+project | jelq | 9.25 s | 108,093 | 14 MB | ✅ exact |
| filter+project | jq-1.7 | 4.08 s | 244,851 | 3 MB | ✅ exact |
| filter+project | jq-1.8.2 | 4.48 s | 223,315 | 2 MB | ✅ exact |
| filter+project | gojq-0.12.20 | 8.38 s | 119,271 | 12 MB | ✅ exact |
| filter+project | jaq-3.2.0 | 4.86 s | 205,953 | 136 MB | ✅ exact |
| streamed sum | jelq | 4.20 s | 237,954 | 14 MB | ✅ exact |
| streamed sum | jq-1.7 | 3.40 s | 294,528 | 3 MB | ❌ **wrong** |
| streamed sum | jq-1.8.2 | 3.81 s | 262,413 | 2 MB | ❌ **wrong** |
| streamed sum | gojq-0.12.20 | 5.03 s | 198,802 | 12 MB | ✅ exact |
| streamed sum | jaq-3.2.0 | 2.05 s | 488,847 | 136 MB | ✅ exact |
| grouped sum (1000 keys) | jelq | 7.03 s | 142,288 | 15 MB | ✅ exact |
| grouped sum (1000 keys) | jq-1.7 | 8.36 s | 119,592 | 3 MB | ❌ **wrong** |
| grouped sum (1000 keys) | jq-1.8.2 | 10.25 s | 97,594 | 2 MB | ❌ **wrong** |
| grouped sum (1000 keys) | gojq-0.12.20 | 113.84 s | 8,784 | 21 MB | ✅ exact |
| grouped sum (1000 keys) | jaq-3.2.0 | 5.08 s | 196,672 | 138 MB | ✅ exact |

Peak RSS of streamed sum, 100,000 vs 1,000,000 records (flat = streaming):

| Tool | small | 10x | 
|---|---|---|
| jelq | 14 MB | 14 MB |
| jq-1.7 | 3 MB | 3 MB |
| jq-1.8.2 | 2 MB | 2 MB |
| gojq-0.12.20 | 12 MB | 12 MB |
| jaq-3.2.0 | 25 MB | 136 MB |

Time to first result while stdin is still open (pipe, no EOF):

| Tool / flags | First output |
|---|---|
| jelq | 1 ms |
| jq-1.8.2 | none within 3 s (buffered) |
| jq-1.8.2 --unbuffered | 0 ms |
| gojq-0.12.20 | 1 ms |
| jaq-3.2.0 | 0 ms |
