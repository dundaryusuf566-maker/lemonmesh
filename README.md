# LemonMesh

**One OpenAI-compatible endpoint for every Lemonade server you run.** LemonMesh sends each request
to the node that will finish it first and long prompts to a node whose context window fits them. It
keeps serving when a node disappears, and it tells your client exactly why when it cannot serve a request.
Pure Python standard library: no dependencies, and no model download to try it.

[![tests](https://img.shields.io/badge/tests-144%20passing-brightgreen)](#testing)
![python](https://img.shields.io/badge/python-3.11%2B-blue)
![deps](https://img.shields.io/badge/dependencies-0-lightgrey)
[![license](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**Demo videos:** [live demo, an unedited screen recording](https://youtu.be/HD3UpE1qp2c) and
[a 50-second walkthrough with captions](https://youtu.be/JuzxEFiQiZQ). Both show the same kind of run: real Lemonade on the laptop below.

> Built for the AMD Lemonade Developer Challenge. Validated with real models on an **AMD Ryzen 7 6800H**
> laptop. Lemonade 2026.50.5 nodes ran on its CPU, on its **integrated AMD Radeon 680M** and on an NVIDIA
> RTX 3070 Ti, pinned per node through Vulkan. An earlier round used a Ryzen 5 5600H.
> Türkçe: [README.tr.md](README.tr.md).

![LemonMesh status page under load: queue slots, nodes with measured speed and context window, routing decisions](docs/images/mesh-status.png)
<sub>The `/mesh` status page during a synthetic demo: a small-window and a large-window node, mixed short and long prompts.</sub>

## What it does

| On a PC (or a few) sharing local models | LemonMesh |
|---|---|
| A CPU node and a GPU node, different speeds | **Speed-aware routing.** Measures each node from live traffic and sends the request where it finishes first. A slower node only helps with a real backlog. |
| Nodes loaded with different context windows | **Context-aware routing.** Windows are read from Lemonade before any request. Long prompts are counted with Lemonade's tokenizer and sent where prompt plus `max_tokens` fit. Prompts that fit nowhere are refused before reaching a model. |
| A node crashes or its model is unloaded | **Failover in about a second.** `standby` nodes cover outages without slowing the fast node. |
| Prompt longer than the context window | **OpenAI-shaped `context_length_exceeded`** with `context_window`, `prompt_tokens`, `overflow_tokens`, instead of a generic 400 |
| Too many concurrent requests | Per-node slot limits, bounded FIFO queue, explicit `429` / `504` |
| The PC is running out of RAM | Free-RAM threshold gates new work on local nodes |
| "Server is up" is not "model is loaded" | Lemonade readiness: loaded, backend alive, `ready` or `busy` |
| Streams cut mid-answer, stuck backends, slow clients | `[DONE]` required, error events forwarded, phase deadlines, upload deadlines, connection cap |
| What is it doing right now? | **`/mesh` status page**: slots, queue, speed per node, routing decisions, refusals |

## Install

```powershell
pip install git+https://github.com/dundaryusuf566-maker/lemonmesh
```

Python 3.11+ and nothing else: the package has no dependencies and includes the status page. Afterwards
`lemonmesh ...` and `python -m lemonmesh ...` are the same command. You can also clone the repository and
run `python -m lemonmesh` from it without installing.

## Try it in 30 seconds (no model needed)

```powershell
lemonmesh demo     # two synthetic nodes (1024- and 4096-token windows) + gateway on :8080
```

Open **http://127.0.0.1:8080/mesh**, then in another terminal:

```powershell
function Ask($text) {
  $body = @{ model = 'demo-model'; messages = @(@{ role = 'user'; content = $text }) } | ConvertTo-Json -Depth 5
  try { $r = Invoke-WebRequest http://127.0.0.1:8080/v1/chat/completions -UseBasicParsing -Method Post -ContentType 'application/json' -Body $body
        "$($r.Headers['X-LemonMesh-Node'])  [$($r.Headers['X-LemonMesh-Context-Check'])]" }
  catch { $_.ErrorDetails.Message }
}
Ask 'Hello'              # short: no tokenizer call, any node
Ask ('x' * 8000)         # ~2000 tokens: counted, routed to demo-large
Ask ('x' * 30000)        # ~7500 tokens: refused before any node, preflight: true
```

The demo nodes are labelled synthetic in every answer: they perform no inference.

## Run with real Lemonade servers

```powershell
# 1. Let LemonMesh read what your Lemonade servers have loaded and write the config
python -m lemonmesh init                                    # finds Lemonade on :13305 (or :8000/api/v1)
python -m lemonmesh init --url cpu=http://127.0.0.1:13305/v1 --url gpu=http://127.0.0.1:13306/v1 --standby cpu

# 2. Serve
python -m lemonmesh serve --port 8081                       # http://127.0.0.1:8081/v1 and /mesh
```

`init` writes `config.local.toml`. For each node it records the slot count from llama.cpp `--parallel`,
plus a comment with the device and the per-request context window:

```toml
[[nodes]]
name = "gpu"
base_url = "http://127.0.0.1:13306/v1"
models = ["Qwen3-0.6B-GGUF"]
max_inflight = 2  # llama.cpp --parallel 2
health_mode = "lemonade"
# Qwen3-0.6B-GGUF: loaded on gpu, context 2048 tokens per request (4096 split over 2 slots)
```

Point any OpenAI client at the gateway:

```python
from openai import OpenAI, BadRequestError
client = OpenAI(base_url="http://127.0.0.1:8081/v1", api_key="unused")
try:
    client.chat.completions.create(model="Qwen3-0.6B-GGUF", messages=[{"role": "user", "content": text}])
except BadRequestError as e:
    if e.code == "context_length_exceeded":   # e.body["lemonmesh"] has context_window, prompt_tokens
        ...
```

**Windows helpers for a CPU + GPU pair on one PC.** Both scripts start Lemonade from a portable data folder.
That folder is `-DataRoot`, `$env:LEMONMESH_DATA_ROOT`, `<repo>\LemonMesh Ekstra` or `D:\LemonMesh`,
whichever is found first. Neither script downloads models.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-local-stack.ps1 -Threads 6   # CPU node :13305 + gateway :8081
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-gpu-node.ps1 -Device Vulkan1 # Vulkan GPU node :13306, pinned
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-gpu-node.ps1 -Device Vulkan0 -Instance igpu -Port 13307 -CtxSize 1024 -Parallel 1  # integrated Radeon
python scripts\validate-mesh.py --output artifacts\my-mesh.json                                # real-model checks
```

## How routing decides

```mermaid
flowchart LR
    R[Request] --> P{Prompt size}
    P -- "bytes ≤ smallest window" --> A
    P -- larger --> T["Lemonade /v1/tokenize"] --> F{Fits some node?}
    F -- no --> X["400 context_length_exceeded<br/>preflight: true"]
    F -- yes --> A[Admission: FIFO queue,<br/>RAM guard, readiness]
    A --> S{Scheduler}
    S -- "node that finishes first<br/>(measured speed, free slots)" --> N1[Active node]
    S -- "no active node can serve" --> N2[Standby node]
```

1. **Fit.** A node is excluded only when the message text alone exceeds its window. Chat templates only
   add tokens, so a prompt that would fit is never refused. Nodes that hold prompt plus `max_tokens`
   are preferred; the request waits for one rather than being cut short on a smaller window.
2. **Finish first.** Each node's time to first output and seconds per token are measured from its own
   streams, as an exponentially weighted average. The head of the queue goes to the node with the earliest
   expected completion. When the fastest node is busy, a slower free node takes the request only if it
   would finish before the fast node drains the whole queue. A held request waits at most the slower
   node's own service time. Unmeasured, reloaded or stale (over 60 s) nodes are measured first.
3. **Standby.** Nodes with `standby = true` take work only when no active node can: it is down, its model
   is unloaded, or its window is too small.

## Measured on a real AMD laptop

Full method, all nine runs, and what each one fixed: **[docs/mesh-validation.md](docs/mesh-validation.md)**.

**Integrated AMD Radeon 680M + RTX 3070 Ti**, each Lemonade node pinned to one GPU. Bursts of 12
concurrent streaming requests, ABCDDCBA, 96 of 96 succeeded
([report](artifacts/mesh-radeon-rtx-2026-12-06.json)):

| Median per burst | Wall time | Tokens/s | First text |
|---|---:|---:|---:|
| Radeon 680M iGPU only | 12.60 s | 63.9 | 5.87 s |
| RTX 3070 Ti only | 2.28 s | 339.7 | 1.06 s |
| Mesh, both active (speed-aware) | 2.55 s | 302.1 | 0.90 s |
| **Mesh, Radeon as standby** | **2.18 s** | **360.7** | **0.89 s** |

In the same run:

- **Failover:** with the RTX model unloaded, the **AMD Radeon took over in 0.84 s** and served every request.
- **Speed-aware routing:** with both active, it gave the 5x slower Radeon only 1 to 2 requests per burst,
  staying within 12 % of the RTX alone. Least-loaded routing had been 77 % slower in the CPU runs below.

**CPU + GPU on the same laptop**, no device pin:

Ryzen 7 6800H, two Lemonade processes serving Qwen3-0.6B Q4_0. Bursts of 12 concurrent streaming requests,
order ABCDDCBA, 96 of 96 succeeded ([report](artifacts/mesh-final-2026-12-06-standby.json)):

| Median per burst | Wall time | Tokens/s | First text |
|---|---:|---:|---:|
| CPU node only | 13.09 s | 60.8 | 5.86 s |
| GPU node only (Vulkan) | 2.71 s | 290.0 | 1.23 s |
| Mesh, both active | 4.39 s | 180.8 | 1.86 s |
| **Mesh, CPU as standby** | **2.90 s** | **269.1** | **1.33 s** |

In the same run:

- **Context routing:** a 1502-token document went to the GPU node's 2048-token window, and a 3278-token
  one was refused with no node touched.
- **Failover:** unloading the GPU model was detected in 0.94 s, and every request then went to the CPU.
- **Recovery:** after the reload, all traffic returned to the GPU.

**What the measurements taught**, each fixed and covered by tests:

- Lemonade reports `backend_health: "busy"` while generating. Treating that as "not ready" turned every
  queued request into a 503 once a generation outlived the 2 s health cache. Single-node setups were affected too.
- llama.cpp divides `ctx_size` by `--parallel`: "4096" with 2 slots means 2048-token prompts.
- Python's default listen backlog of 5 delayed the 6th simultaneous client by ~1 s.
- A fast GPU stream packs several tokens into one SSE event, so speed must be counted in tokens, not events.
- **On one PC, running a CPU node next to a GPU node slows the GPU more than the CPU adds.** That is why
  the mesh with both nodes active loses to the GPU alone. `standby` keeps the GPU's speed and adds
  failover. Limiting threads (CPU `--threads 6`, GPU `--threads 2`) narrowed the gap, from 4.52 to 3.46 s, but did not close it.
- Lemonade reserves llama-server's `--device`. Pin a GPU with `GGML_VK_VISIBLE_DEVICES` instead:
  `start-gpu-node.ps1 -Device Vulkan0` does it for the one Lemonade process it starts.

**Earlier single-node results** (Ryzen 5 5600H, Lemonade CPU):

- **Gateway overhead is in the noise:** 0.830 s direct versus 0.826 s through LemonMesh (median), with
  identical answers ([report](artifacts/lemonade-stack-benchmark-2026-12-06.json)).
- **Profiling removed 30–38 ms per request** that went to reloading the Windows certificate store
  ([report](artifacts/transport-comparison-2026-12-05.json)).
- **Workloads checked:** code generation, needle-in-document lookups at 145–705 tokens, overflow and
  recovery, and four concurrent chats that kept their answers apart. This suite was re-run on the
  6800H with 11 of 11 transport and 6 of 6 answer checks passing ([report](artifacts/workloads-0.2.5.json),
  [method](docs/workload-validation.md)).

## API

| Endpoint | Behaviour |
|---|---|
| `POST /v1/chat/completions` | JSON and SSE passthrough; bytes forwarded unchanged |
| `GET /v1/models` | Configured model IDs |
| `GET /health` | Gateway liveness and version |
| `GET /ready` | `200` if at least one node has a ready model, else `503` |
| `GET /mesh/status` | JSON: nodes, including speed, windows, devices, `standby` and counters; queue; RAM; routing decisions; rejections |
| `GET /mesh` | Status page: static, CSP-locked, no data without the API key |

| Status | Meaning |
|---|---|
| `400` + `context_length_exceeded` | Prompt does not fit; `lemonmesh.preflight` tells whether a node was ever contacted |
| `403` | Foreign `Host` or cross-site `Origin`: browser protection on a loopback gateway |
| `404` / `408` / `413` | Unknown model / body upload too slow / body over 1 MiB |
| `429` | Admission queue full, or waiting disabled |
| `503` | No ready node, or connection cap reached |
| `504` | Queue wait timeout, or upstream deadline before the response started |

Response headers:

- `X-LemonMesh-Node`: the node that served the request.
- `X-LemonMesh-Admission-Ms`: time spent on health checks and in the queue.
- `X-LemonMesh-Context-Check`: `byte_bound`, `tokenizer; prompt_tokens=N` or `unavailable`.
- `X-LemonMesh-Error-Code`: set when the request fails.

## Research track: speculative decoding

Spreading one generation across devices needs a draft/verify split. LemonMesh measures whether that can pay
off; nothing here is on by default.

- **Native greedy verifier:** a [C++ verifier](native/README.md) against llama.cpp `59b716523` checks a
  draft block in one `llama_decode` and rolls back rejected tokens in the KV cache. It is exposed through
  a [loopback session API](docs/verifier-protocol.md).
- **Independent draft model:** with a Q2_K draft and a Q4_0 target, 48 of 48 tokens matched target
  decoding, and incremental KV sync processed 36 tokens instead of 274 ([docs](docs/draft-kv-sync.md)).
- **Adaptive draft-block length:** 8.6 % faster than fixed blocks ([docs](docs/adaptive-blocks.md)).
- **Lemonade's n-gram speculation:** 3.9 % faster on repetitive text, 12.5 % slower on prose ([docs](docs/lemonade-ngram.md)).

**Honest conclusion:** with a 0.6B target, a same-size draft is not cheap enough, and plain decoding is still
faster ([analysis](docs/lemonade-integration.md)). The pieces are ready for the case where it should pay off:
a large target on a GPU and a small draft on a CPU.

## Testing

```powershell
python -m unittest discover -s tests -v
```

144 tests run over real loopback HTTP with synthetic nodes. They cover:

- scheduler rules, a fast/slow mesh that must match its fast node, and standby behaviour;
- context budgeting and preflight refusals, `init` against fake Lemonade servers, and the busy-readiness regression;
- queue fairness and cancellation, RAM gating, deadlines and SSE integrity;
- error mapping, browser-safety headers, the status page, and the verifier and draft logic.

CI runs on Windows and Linux with Python 3.11–3.13. Real-model checks are the scripts under `scripts/`
(`validate-mesh.py`, `validate-workloads.py`, `check-real-inference.py`, `probe-busy-health.py`).

## Security and limits

- **Listening and auth.** Listens on localhost by default. Any other bind address requires `LEMONMESH_API_KEY`
  (Bearer). On a network, put it behind TLS or a tunnel. On loopback, foreign `Host` and cross-site `Origin`
  headers are refused, which stops other web pages and DNS rebinding from using your models.
- **Upstream keys and logging.** Upstream keys come only from environment variables named in the config.
  Redirects and ambient proxies are not followed. Prompts are never logged.
- **Server.** Built on Python's standard HTTP server: suitable for a desk, lab or LAN, not the open internet.
- **Measured scope.** Multi-machine speed-ups are not measured yet. On one PC the measured value is
  failover and context routing at the fastest GPU's speed. The RAM guard limits new admissions; it does not predict
  OOM. The tokenizer pre-check assumes every node serving a model ID uses the same GGUF tokenizer.

## Roadmap

1. ✅ Real Lemonade end-to-end, readiness (including `busy`), queue, RAM guard, deadlines, structured errors
2. ✅ Status page, `init`, two-node mesh with speed-aware and context-aware routing, standby failover
3. ✅ Per-GPU nodes: integrated AMD Radeon 680M as standby for an RTX 3070 Ti, failover measured
4. ⏭ Two machines on a LAN, where speed-aware routing should add throughput
5. ⏭ Cross-device draft/verify with a small draft and a large target

Release history: [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
