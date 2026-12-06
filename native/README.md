# Native greedy token-block verifier

> Türkçe: [README.tr.md](README.tr.md)

This experimental C++ adapter evaluates a candidate token block against the KV cache of a real llama.cpp
target model. It was verified on Windows x64 with llama.cpp commit `59b716523` and Qwen3-0.6B Q4_0. It is
not wired into the running chat gateway; there is a separate
[experimental loopback service](../docs/verifier-protocol.md).

## What it does

`GreedyVerifier::reset()` feeds the prompt to the target engine. `verify(draft, budget)`:

1. Validates the candidate token range, a block length of 1–8 tokens, and the context capacity.
2. Uses the target logits already computed for the first candidate, processes the whole candidate block
   in a single `llama_decode` call, and takes the logits at every position it needs.
3. Accepts the longest prefix that matches the target's argmax tokens. At the first mismatch it picks the
   correction token; if all candidates are accepted, it picks the next token.
4. Removes the rejected suffix, or the part beyond the output budget, from the real KV cache with
   `llama_memory_seq_rm`, then runs one extra decode for the correction or next token.
5. Checks the final KV position against the number of processed tokens.
   - An accepted EOS ends generation; a wrongly proposed EOS is not accepted.
   - A zero budget leaves the state unchanged.

An engine error or an unsupported rollback marks the session unusable; nothing continues until `reset()`
is called. This prevents silent KV corruption after a failure. It is not a durable transaction log or a
network-level atomic commit.

## Build and test

Prerequisites:

- MinGW-w64 `g++` on PATH;
- the existing Lemonade CPU runtime in the data folder (`LEMONMESH_DATA_ROOT`, `LemonMesh Ekstra` or
  `D:\LemonMesh`).

Nothing downloads models or DLLs. If missing, only the seven small headers from the same commit are
downloaded into `artifacts/native/include`, and a different engine commit is refused.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\build-native-verifier.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\test-native-verifier.ps1
```

`-RuntimeDir`, `-ModelPath` and `-ReportPath` accept custom paths. The execution policy in the commands
applies only to the PowerShell process being started; it is needed because of Windows PowerShell 5.1's
default script restriction.

Safeguards:

- At least 1 GiB of available RAM is required before the test starts.
- If the test does not finish in 120 seconds, only the process it created is stopped; existing services
  are left alone.
- Earlier reports are never overwritten.
- The DLL search path is set only for the duration of the test and restored afterwards.

Source code lives in `native/`. The exe, the engine headers and the logs stay in `artifacts/`, outside git.
The adapter uses the older batch C API, which is still present in the pinned version; a different engine
version needs a fresh compatibility check.

## Result, December 5, 2026

All 30 scenario groups passed on the real CPU model:

- all candidates correct, and errors at positions 0, 2 and 3, for three prompts;
- accepted output plus the next eight tokens matching an independent normal greedy run;
- state continuity across consecutive blocks, and the final KV position;
- the output budget, a zero budget, and 1- and 8-token block limits;
- empty, negative, out-of-vocabulary and over-long blocks rejected without changing state;
- stopping on a real EOS, rejecting a wrong draft EOS, and no change after EOS;
- context overflow rejected without changing the KV state.

Report: `artifacts/native-verification-ps51-verified-2026-12-05.json`. It includes the SHA256 of the
model, the llama DLL and the test exe, the engine version, and the passing scenarios. The build and test
scripts were also verified on Windows PowerShell 5.1.

## Limits of the evidence

Candidates for the test are prepared from normal target output, with wrong candidates injected in a
controlled way. That is an oracle test fixture, not an independent draft model.

- **What is real:** target evaluation and KV rollback.
- **Not claimed:** a speed-up, network inference, or correctness for probabilistic sampling.
- **Scope of the match:** measured for the model, quantisation, prompts and argmax generation tried; it is
  not a guarantee for every model.

The native session has a single owner and a single sequence, and is not thread-safe. The Python loopback
layer serialises access and checks the session ID, version and offset, request replays, and the
target/prefix match. The optional Bearer key lives in the HTTP layer; the native pipe is used only by the
owning process.

The maximum context is 512 and the block length 8. Grammar, penalties, temperature sampling and custom
sampler chains are outside this verifier's scope.

The bounded loopback session protocol and the correctness experiment with a separate Q2_K draft model
were completed. The [independent draft experiment](../docs/independent-draft.md) explains the memory
limit and the cost of swapping models. The native oracle tests are kept separately.

Source interface: [llama.h at 59b716523](https://github.com/ggml-org/llama.cpp/blob/59b716523/include/llama.h).
