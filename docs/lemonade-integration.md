# Lemonade integration and where the gains stop

> Türkçe: [lemonade-integration.tr.md](lemonade-integration.tr.md)

## The working product path

`Client → LemonMesh :8081/v1 → Lemonade :13305/v1 → model`

Real JSON/SSE chat works with Lemonade 2026.50.5 and Qwen3-0.6B Q4_0. LemonMesh applies model routing,
capacity limits, a FIFO queue and the local RAM guard.

The one-command `scripts/start-local-stack.ps1` was added on December 6, 2026. It:

- checks the runtime and model files;
- starts the installed Lemonade and the gateway in hidden processes when needed;
- does not report success until the target model and node are ready;
- on failure, stops only the processes that run started;
- never downloads a model and never replaces another loaded model.

It is meant for a local single-PC setup. When it succeeds, the services keep running in the background.
For a second node on the GPU, see `scripts/start-gpu-node.ps1` and
[mesh-validation.md](mesh-validation.md).

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/start-local-stack.ps1
python scripts/check-real-inference.py --gateway-url http://127.0.0.1:8081/v1
```

JSON and complete SSE responses were verified through the real running gateway. The API model is
`Qwen3-0.6B-GGUF`, not `demo-model`. The native verification API and the independent-draft experiments
are separate from this chat path.

## Current Lemonade measurement

Method: 4 paired requests, a 64-token output cap, a warm-up for each path, and alternating direct and
gateway order. All eight requests succeeded and all four answer pairs matched.

| Median | Direct Lemonade | Through LemonMesh |
| --- | --- | --- |
| Total time | 0.830 s | 0.826 s |
| First text | 39.1 ms | 49.2 ms |
| Effective tokens/s | 77.14 | 77.59 |

The prompt cache was not cleared, and the second request of each pair used more cached tokens. The
difference is therefore neither an isolated gateway cost nor a speed-up. Raw report:
`artifacts/lemonade-stack-benchmark-2026-12-06.json`.

## Why the speculative path does not pay off yet

The Q2_K draft and the Q4_0 target are different weights of the same 0.6B-parameter model. A smaller file
does not mean a cheap enough draft. In the six adaptive cases of the latest ABBA report:

- Draft preparation and generation: about 1.965 s.
- Target verification HTTP calls: about 1.643 s.
- Total, including session open and close: about 3.791 s.
- Plain target generation for the same six cases: about 1.386 s.

The draft stage alone takes longer than plain target generation. The KV and block-size improvements are
not evidence of an overall speed-up for this model pair. These figures come from the native experiment and
are not directly comparable to the chat benchmark above.

Source: `artifacts/block-policy-abba-ready-2026-12-06.json`.

## Next priorities (as of 0.2.x)

No further research phase is needed to use Lemonade; the product path is ready. The priority was to
deliver measured benefit on top of it:

1. **n-gram path:** the n-gram path, which runs no extra neural network, was measured in the real
   Lemonade chat flow in [a 24-response experiment](lemonade-ngram.md). It brought a small gain on
   repetitive prompts and a loss on normal prose, so it is not enabled in general. More representative
   workloads are needed.
2. **Method choice:** use a method only on workloads where it passes its own correctness and repeated-cost
   checks, and keep the normal Lemonade path elsewhere.
3. **Native draft verifier:** integrating it into the Lemonade engine is separate engine-adapter work.
   Adding a token list to the standard chat API is not enough, and this is not presented as finished
   Lemonade speculative support.

NPU use, layer splitting and LAN KV transfer are not implemented. 0.3.0 added routing across several
Lemonade nodes on one PC, with measured results and limits in [mesh-validation.md](mesh-validation.md).
