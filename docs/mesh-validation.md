# Two-node mesh on one AMD laptop: what nine real runs taught the gateway

December 6, 2026. One laptop: AMD Ryzen 7 6800H (8 cores / 16 threads), 16 GB RAM, an AMD Radeon 680M
iGPU (`Vulkan0`) and an NVIDIA RTX 3070 Ti Laptop GPU (`Vulkan1`). Two independent Lemonade 2026.50.5
processes serve the same Qwen3-0.6B Q4_0 GGUF:

| Node | Lemonade | Backend | `ctx_size` | Slots | Per-request window |
|---|---|---|---:|---:|---:|
| `local-cpu` | `:13305` (`scripts/start-local-stack.ps1`) | llama.cpp CPU | 1024 | 1 | 1024 |
| `local-gpu` | `:13306` (`scripts/start-gpu-node.ps1`) | llama.cpp Vulkan b12973 | 4096 | 2 | 2048 |

In runs 1 to 8 the GPU node was started without a device pin, so llama.cpp chose the Vulkan device.
Lemonade does not log that choice, so those runs make no claim about which GPU was used. Run 9 pins each
node to one GPU (see "Pinned devices" below).

```powershell
python scripts\validate-mesh.py --output artifacts\my-mesh.json
```

The script starts temporary in-process gateways on free ports. It sends bursts of 12 concurrent streaming
requests (`max_tokens` 96, temperature 0, thinking off) to each configuration in mirrored order, so a
drift in time hits both sides. Warm-up bursts are excluded. It then checks context routing with the real
tokenizer, unloads the GPU node's model to test failover, and reloads it with its original options. If
anything fails, `finally` puts the model back. Every run writes a JSON report; all nine runs from that
evening are kept, including the failed ones.

## Final result

`artifacts/mesh-final-2026-12-06-standby.json`, order ABCDDCBA, 96 of 96 requests succeeded.

| Median per 12-request burst | Wall time | Generated tokens/s | First text |
|---|---:|---:|---:|
| CPU node only | 13.09 s | 60.8 | 5.86 s |
| GPU node only | 2.71 s | 290.0 | 1.23 s |
| Mesh, both nodes active, speed-aware routing | 4.39 s | 180.8 | 1.86 s |
| **Mesh, CPU as `standby`** | **2.90 s** | **269.1** | **1.33 s** |

All ten checks passed:

- **Standby stayed idle while the GPU served** (24 of 24 requests on `local-gpu`).
- **Context routing used the real tokenizer.**
  - A 1502-token document went to the GPU node with its 2048-token window.
  - The CPU-only gateway refused the same document: it fits nowhere it can reach.
  - A 3278-token document was refused before reaching any node (`preflight: true`).
- **Failover:** the gateway noticed the unloaded GPU model in 0.94 s, and all 6 requests were served by the CPU.
- **Recovery:** after the reload, 12 of 12 requests went back to the GPU.
- **No leaked slots:** no queue entries or in-flight counters were left behind.

The standby mesh's 2.90 s sits inside the GPU-only run's own spread (2.24 to 3.19 s between bursts). The
claim is "as fast as the best node, plus failover and context routing", not a speed-up over it.

## How we got there: each run found a bug

| Run (report in `artifacts/`) | What it showed | Fix |
|---|---|---|
| `mesh-2026-12-06-busy-readiness-bug.json` | 9 of 48 requests succeeded; the rest were 503 "No ready node" from the gateway. Lemonade served every request it received. | `scripts/probe-busy-health.py` showed that while generating, Lemonade reports `backend_health: "busy"`, `status: "in_use"` (`busy-health-cpu.json`, `busy-health-gpu.json`). The gateway only accepted `"ready"`, so once a request outlived the 2 s health cache, every queued request got 503. This also affected single-node setups. `busy` is now routable. |
| `mesh-2026-12-06-stale-busy-race.json` | Still 503s, after a first, too-narrow fix. | When a slot frees while the cached health still says "busy", the gateway now forces a fresh probe before rejecting anyone. |
| `mesh-2026-12-06.json` | 48 of 48 succeeded. Mesh 4.20 s versus CPU-only 13.08 s. | Not a fix. The question it raised: was the gain from routing, or just from having a GPU? This run had no GPU-only baseline. |
| `mesh-final-2026-12-06.json` | GPU-only 2.42 s beat the mesh's 4.29 s. The long-document check failed: Lemonade answered `context_window: 2048` for a node configured with 4096. | (1) llama.cpp splits `ctx_size` across `--parallel` slots, so windows are now `ctx_size / parallel` unless `--kv-unified`. (2) Least-loaded routing replaced by speed-aware routing (`lemonmesh/scheduler.py`). A 12-way burst in a synthetic test also exposed Python's listen backlog of 5: the 6th client waited ~1 s for a TCP retransmit. The backlog now follows `--max-connections`. |
| `mesh-final-v2-2026-12-06.json` | The gateway measured the GPU at 2.6 tokens/s, really ~85 per stream. After the failover reload, it never sent the GPU work again. | Speed counted SSE events, and the GPU packs several tokens per event. Speed now uses `usage.completion_tokens` or generated characters. Estimates reset on model reload and are re-measured after 60 s, so a wrong estimate cannot starve a node. |
| `mesh-final-v3-2026-12-06.json` | Speeds measured correctly; all checks passed. The mesh was still 1.8x slower than GPU-only. | Per-request timings: GPU requests took 0.5 to 1.1 s while the CPU node was generating, against 0.25 to 0.4 s alone. The two processes contend on one PC. |
| `mesh-threads-2026-12-06.json` | CPU `--threads 6`, GPU `--threads 2` (llama.cpp's default is 8 each, and the thread pool spins). Mesh improved from 4.52 to 3.46 s, but did not reach GPU-only (2.45 s). | Thread contention explains part of it. The rest fits shared memory bandwidth: CPU decoding saturates DDR5, and an integrated GPU reads weights from the same RAM. Not proven; the GPU device was not pinned. |
| `mesh-final-2026-12-06-standby.json` | Table above. | `standby = true`: a node that only takes work when no active node can serve it. |

## Pinned devices: AMD Radeon 680M iGPU + NVIDIA RTX 3070 Ti

Lemonade reserves llama-server's `--device` argument and rejects it in `llamacpp_args` (`model_load_error`:
"Argument '--device' is managed by Lemonade and cannot be overridden"). llama.cpp's Vulkan backend also
honours `GGML_VK_VISIBLE_DEVICES`. `scripts/start-gpu-node.ps1 -Device VulkanN` sets that variable only for
the Lemonade process it starts, and the llama-server it launches inherits it. A dry check with
`llama-server --list-devices` lists only the AMD Radeon(TM) Graphics for `0` and only the RTX 3070 Ti for `1`.

Nodes for this run:

- `radeon-igpu` on `:13307`: the 6800H's integrated Radeon 680M, `ctx_size 1024`, 1 slot.
- `rtx` on `:13306`: `ctx_size 4096`, 2 slots, so 2048 tokens per request.

The CPU node was not running. Report: `artifacts/mesh-radeon-rtx-2026-12-06.json`, ABCDDCBA, 96 of 96 requests succeeded.

| Median per 12-request burst | Wall time | Generated tokens/s | First text |
|---|---:|---:|---:|
| AMD Radeon 680M only | 12.60 s | 63.9 | 5.87 s |
| RTX 3070 Ti only | 2.28 s | 339.7 | 1.06 s |
| Mesh, both active, speed-aware routing | 2.55 s | 302.1 | 0.90 s |
| **Mesh, Radeon as `standby`** | **2.18 s** | **360.7** | **0.89 s** |

All ten checks passed:

- **Failover:** the RTX model's absence was detected in 0.84 s, and **the AMD Radeon iGPU served all 6
  requests** of the failover burst.
- **Recovery:** all traffic returned to the RTX after the reload.
- **Context routing:** the 1502-token document went to the RTX's 2048-token window; the 3278-token one
  was refused before any node.

The gateway measured 65 tokens/s per stream on the Radeon and 240 on the RTX. With both nodes active,
speed-aware routing gave the Radeon 1 to 2 requests per burst and stayed within 12 % of the RTX alone.
With the CPU as the slow node (runs 6 to 8) the same comparison was 62 to 77 % slower. The standby
mesh's 2.18 s is within the RTX-only spread (2.13 to 2.44 s).

Two observations, not proven:

- On this laptop the integrated Radeon generated about as fast as the 8-core CPU (64 vs 61 tokens/s for
  this 0.6B model). Both read weights from the same DDR5.
- The two GPUs interfered with each other far less than CPU and GPU did, which fits the shared-resource
  explanation above.

## What this means for Lemonade users

- **On one PC, a CPU node next to a GPU node is a safety net, not extra speed.** Run both at once and the
  GPU slows down more than the CPU adds. Mark the CPU node `standby = true`, for example with
  `python -m lemonmesh init --url cpu=http://127.0.0.1:13305/v1 --url gpu=http://127.0.0.1:13306/v1 --standby cpu`.
  You keep GPU speed and gain automatic failover.
- **Give the GPU process few host threads.** `scripts/start-gpu-node.ps1` defaults to `--threads 2`.
- **`--parallel N` divides the context window.** A model loaded with `ctx_size 4096 --parallel 2` takes
  2048-token prompts, not 4096. `lemonmesh init` prints the per-request window.
- **Pin GPUs with `GGML_VK_VISIBLE_DEVICES`, not `--device`.** Lemonade reserves `--device`.
  `start-gpu-node.ps1 -Device Vulkan0` handles this for you. An integrated Radeon makes a useful standby
  for a discrete GPU.
- **Speed-aware routing is for nodes that do not share a bottleneck.** With a 5x slower Radeon active
  next to the RTX, it kept the mesh within 12 % of the RTX alone. A real speed-up needs nodes of comparable
  speed that do not contend, such as separate machines, which this test did not have.

## Limits

- **One laptop, one small model, one evening.** Bursts of 12 requests with 96-token outputs. Variance
  between identical bursts was up to ±20 %. These are functional results with honest timings, not a benchmark.
- **Contention cause not isolated.** Runs 1 to 8 did not pin the GPU, so the cause of the CPU/GPU contention
  (memory bandwidth versus host threads) was not isolated.
- **Not tried:** larger models, where speed gaps and memory pressure differ, and separate machines.
