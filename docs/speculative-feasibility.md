# Speculative decoding feasibility (December 5, 2026)

> Türkçe: [speculative-feasibility.tr.md](speculative-feasibility.tr.md)

## Decision

Speculative decoding works at the local engine level. A LemonMesh feature that combines a small draft model
and a large target model over the network does not exist yet. The standard HTTP APIs we examined do not
look sufficient to build this only by routing chat requests.

The engine adapter and a bounded loopback protocol are complete. The
[independent Q2_K draft experiment](independent-draft.md) is documented separately.

## Version examined, and evidence

- Lemonade: 2026.50.5.
- Installed llama.cpp: 1.1.0-dev, build 12973, commit `59b716523`.
- CPU: Ryzen 5 5600H; 6 threads, 1024 context, one slot in the experiment.
- Model: the existing Qwen3-0.6B Q4_0; no new weights were downloaded.

**Speculative types.** The installed binary's `--help` lists several speculative types, including
`draft-simple` and `ngram-simple`. A draft model is passed as a local file with `--spec-draft-model`. In
this version the draft implementation works on the model context inside the same process and checks
tokenizer compatibility.
[Version-pinned speculative implementation](https://github.com/ggml-org/llama.cpp/blob/59b716523/common/speculative.cpp)

**Per-request settings.** In the request schema, per-request speculative settings, including
`speculative.type`, are disabled inside `#if 0`. So adding a field to the request body cannot be assumed
to enable the feature; the experiment uses engine start-up flags instead.
[Request schema](https://github.com/ggml-org/llama.cpp/blob/59b716523/tools/server/server-schema.cpp)

**No verify endpoint.** Lemonade's documented llama.cpp endpoints include tokenize and slot cache
operations. The engine's HTTP route table has no endpoint for verifying, committing or rolling back an
externally proposed token block. That does not mean no fork or future version can offer such an interface.
[Lemonade API](https://lemonade-server.ai/docs/api/llamacpp/),
[engine routes](https://github.com/ggml-org/llama.cpp/blob/59b716523/tools/server/server.cpp)

## The real experiment

`scripts/speculative-probe.py` runs the installed engine in temporary localhost processes in the order
`none → ngram-simple → ngram-simple → none`.

- **Warm-up:** an 8-token warm-up request in each process is excluded.
- **Sampling:** two workloads, a 96-token cap, temperature 0, seed 123 and `cache_prompt=false`.
- **N-gram settings:** match length 3, draft length 8.
- **Isolation:** the normal Lemonade and LemonMesh configurations are not touched.

The n-gram method proposes candidates from the token history. It is not a second neural network and not
network-side drafting, and `--spec-synth-*` was not used.

Prometheus counter deltas before and after each request give the real number of drafted and accepted
tokens. A missing counter is not assumed to be zero, and every process is shut down at the end.

| Workload | Normal median time | N-gram median time | Drafted / accepted (per sample) |
|---|---:|---:|---:|
| Repetitive input | 1.678 s | 1.395 s | 9 / 2 (22.2 %) |
| Normal explanation | 1.234 s | 1.291 s | 21 / 5 (23.8 %) |

For each workload, the generated token sequences of all four runs were identical. That only shows
agreement on the greedy samples tried.

- **Sample size:** each mode and workload had two samples.
- **Not controlled:** the OS file cache, thermal state and background load were not cleared.
- **Repetitive prompts:** a repetitive prompt does not guarantee repetitive output, as the low acceptance
  rate shows.

No general speed-up or LAN performance is claimed from these results.

Raw report: `artifacts/speculative-probe-2026-12-05.json`. It records the versions, the model SHA256, the
start commands, token hashes, counters, timings and model outputs. Run logs are the `.run-N.log` files
next to it.

## Adapter scope and progress

The local greedy block verification and KV rollback core is now implemented and verified in 30 real
engine scenarios. The [native adapter](../native/README.md) describes its scope and how to re-run it. The
bounded [loopback session protocol](verifier-protocol.md) was also verified against the real worker.
Multi-device network deployment has not been done.

The first scope is greedy decoding; probabilistic sampling is a separate stage.

1. **Open a session on the target engine.** Model and tokenizer fingerprints, the context limit and the
   generation settings are fixed. Draft and target must use the same token IDs.
2. **Propose candidates.** The draft side sends at most k candidate tokens. The request carries the
   session version, the processed token position, a prefix digest and an operation ID that tells retries
   apart.
3. **Verify in one batch.** The target evaluates the candidate positions together and finds the longest
   prefix that matches greedy target decoding. At the first mismatch it produces the correction token; if
   all match, the next token. EOS and the output limit are guarded separately.
4. **Roll back the rejected suffix.** Its KV state is removed. The accepted prefix and the next token are
   committed atomically with the session version, and the draft side's context is moved to the same point.
5. **Handle timeouts safely.** A timeout or resend never applies a previous step twice. Context drift is
   never silently accepted; it requires resynchronisation.

Verification will not move to a network protocol before it passes equivalence tests against normal
token-by-token generation. Sending normal chat requests to the target and comparing outputs afterwards
does not replace this adapter and does not count as accelerated verification.

Probabilistic decoding additionally needs the draft and target distributions, a correct acceptance test
and correction sampling on rejection. Greedy matching will not be presented as correctness for that mode.

**Cost model.** The sequential cost `draft generation + network round trip / serialisation + batched
verification and rollback` must be shorter than producing the same tokens normally on the target. No
speed-up is assumed until acceptance rate, block length and network latency are measured together.

**Where it stands.** In the running release, n-gram is not enabled automatically. Verifying small
candidate blocks and rolling back KV in-process, plus the loopback session protocol, are complete. A
tokenizer-compatible Q2_K draft source was verified on three real prompts. The
[draft KV update](draft-kv-sync.md) was completed on December 6; the single-model resident mode is not a
speed experiment.
