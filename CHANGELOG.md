# Changelog

## 0.3.0 — 2026-12-06: a real heterogeneous mesh

Validated on one AMD Ryzen 7 6800H laptop running two Lemonade 2026.50.5 processes: a CPU node
and a Vulkan GPU node. Every item below came out of a measurement; the raw reports are in `artifacts/`.

- **Speed-aware routing** (`lemonmesh/scheduler.py`). The gateway measures each node's time to first
  output and seconds per token from its own traffic, then sends the head of the queue to the node
  expected to *finish* it first. A slower node only takes work when it would finish before the faster
  nodes could drain the backlog. A request held for a faster node waits at most the slower node's own
  service time. Least-loaded routing had made the CPU+GPU mesh 1.8x slower than the GPU alone.
- **`standby` nodes** take work only when no active node can serve the request: it is down, its model is
  unloaded, or its window is too small. On one PC, running the CPU node next to the GPU node slowed the
  GPU more than the CPU added. Mesh with both active: 4.39 s per 12-request burst. GPU alone: 2.71 s.
  Mesh with the CPU on standby: 2.90 s, plus failover in 0.94 s. `init --standby NAME` writes the flag.
  `start-gpu-node.ps1` gives the GPU process 2 host threads and `start-local-stack.ps1 -Threads N` limits
  the CPU node; limiting threads alone cut the gap from 4.52 to 3.46 s.
- **Context-aware routing** (`lemonmesh/context.py`). Context windows are read from Lemonade's
  `/health` before any request is sent. Prompts are measured with a free UTF-8 byte bound, or with
  Lemonade's `/v1/tokenize` when the bound is too large. A prompt goes to a node that holds prompt plus
  `max_tokens`; a prompt that fits no node is refused with `preflight: true` and never reaches one.
- **llama.cpp per-slot windows.** `ctx_size` is divided by `--parallel` (unless `--kv-unified`). The GPU
  node's "4096" is 2048 per request; Lemonade's own overflow error confirmed it.
- **Fix: busy nodes were treated as unavailable.** While generating, Lemonade reports
  `backend_health: "busy"` (measured with `scripts/probe-busy-health.py`). The gateway only accepted
  `"ready"`, so any request longer than the 2 s health cache made every queued request fail with 503.
  This affected single-node setups too. `busy` is now routable. A node that finishes work while
  reporting "not ready" triggers a fresh probe before anyone is rejected.
- **Fix: listen backlog of 5.** Python's `socketserver` default made the 6th+ simultaneous client wait
  ~1 s for a TCP retransmit (or be refused). The backlog now matches `--max-connections`.
- **Fix: speed was measured in SSE events.** The GPU stream packs several tokens per event, so the GPU
  looked 35x slower than it was. Speed now uses `usage.completion_tokens` or the generated characters.
  Estimates reset when a model is reloaded and are re-measured after 60 s, so a wrong estimate cannot
  starve a node forever.
- **`/mesh` status page**: capacity slots, queue, measured speed per node, routing decisions, memory and
  rejections. Static, dependency-free, CSP-locked, readable without the API key while all data stays
  behind it.
- **`lemonmesh init`** writes the node config from running Lemonade servers: loaded models, device,
  per-request window and `--parallel` slot count. `--url gpu=http://...` names nodes. `serve` now
  defaults to `config.local.toml` and explains a missing or placeholder config instead of a traceback.
- **Browser safety.** A loopback gateway without a key accepted cross-site `text/plain` POSTs from any web
  page, and DNS rebinding could read responses. Foreign `Host` and `Origin` headers now get 403.
- Config validation rejects unknown keys such as `max_inflght`. It also rejects internal counters such
  as `inflight`, which could previously be set from TOML.
- `scripts/start-gpu-node.ps1` starts another Lemonade on a GPU (Vulkan: AMD Radeon and NVIDIA alike).
  `-Device VulkanN` pins one GPU through `GGML_VK_VISIBLE_DEVICES`, because Lemonade rejects `--device` in
  `llamacpp_args`. `-Instance` runs several GPU nodes side by side. Measured pair, integrated Radeon 680M +
  RTX 3070 Ti: the Radeon took over in 0.84 s when the RTX model was unloaded. The mesh with the Radeon on
  standby ran at RTX speed (2.18 vs 2.28 s per burst).
  `scripts/validate-mesh.py` compares CPU-only, GPU-only and mesh in ABCCBA order, then checks
  context routing, failover and recovery against real models.
- The demo now runs nodes with 1024- and 4096-token windows, so context routing is visible without a model.

## 0.2.5 — 2026-12-06

- **Structured upstream errors.** When Lemonade rejects a request (for example a
  prompt larger than the loaded context window), the gateway now returns an
  OpenAI-compatible error with `code: "context_length_exceeded"`,
  `param: "messages"` and a `lemonmesh` object holding `context_window`,
  `prompt_tokens`, `overflow_tokens`, the node name and a remediation hint.
  Previously every upstream 4xx became a generic `"Upstream rejected request"`.
  The raw backend payload is never echoed; messages are bounded to 1000 characters.
- Request-caused rejections (context overflow, 400/404/413/422) are counted as
  `rejected` instead of node `failures`; `/mesh/status` adds per-node
  `rejected` and learned `context_windows`, plus a global `rejections` block.
- An `{"error": ...}` event inside an SSE stream is forwarded to the client before
  the connection closes, so OpenAI SDKs raise it instead of seeing a silent cut.
- Responses carry `X-LemonMesh-Error-Code` on upstream errors.
- The synthetic demo node simulates a 1024-token context window, so overflow
  handling can be seen without a model.
- Portable data root: runtime/model paths resolve from `LEMONMESH_DATA_ROOT`,
  then `<repo>/LemonMesh Ekstra`, then `D:\LemonMesh`. The launchers repoint
  Lemonade's `models_dir` when the data folder has moved to another PC.
- `scripts/validate-workloads.py` checks that the overflow error code survives the gateway.
- Repository: English README (Turkish in `README.tr.md`), CI on Windows/Linux ×
  Python 3.11–3.13, JSON evidence reports published under `artifacts/`,
  machine-local runtime/model folders excluded from git.
- Removed an unreachable `urllib.HTTPError` handler from the request path.

## 0.2.4 — absolute client upload deadlines
`--header-timeout` / `--body-timeout`; trickling bytes no longer extends the deadline. See `docs/upload-limits.md`.

## 0.2.3 — connection limit and queued health refresh
`--max-connections` bounds handlers, including ones still waiting for headers. See `docs/resource-limits.md`.

## 0.2.2 — fast cancellation and phase budgets
Separate connect / first-output / idle / total deadlines (10/60/30/300 s). See `docs/request-lifecycle.md`.

## 0.2.1 — core hardening
See `docs/core-hardening.md`.

## 0.2.0 — admission queue and RAM guard
Bounded FIFO queue (429 / 504 semantics), local free-RAM threshold, Lemonade model-readiness health mode.

## 0.1.1 — transport cost fix
TLS context built once per process instead of per request (Windows certificate store reload cost 30–38 ms per call).

## 0.1.0 — first prototype
Capacity-aware routing, JSON and SSE passthrough, synthetic demo.
