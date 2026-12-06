# N-gram experiment in the Lemonade chat API

> Türkçe: [lemonade-ngram.tr.md](lemonade-ngram.tr.md)

December 6, 2026: Qwen3-0.6B Q4_0, Lemonade 2026.50.5 and its CPU engine. Requests went through the real
`LemonMesh :8081/v1/chat/completions → Lemonade → llama.cpp` path. No separate native verifier and no
second model were used.

## Method

`scripts/probe-lemonade-ngram.py` records the current model settings, then, if the model is idle and the
queue is empty, runs the order normal / n-gram / n-gram / normal twice.

- **Mode switch:** reloads through Lemonade `/load` with `llamacpp_args`, and checks that the real engine
  start command carries the `--spec-type` value.
- **Counters:** real proposal and acceptance counts are read from the engine's Prometheus counters. A
  missing counter is not taken as zero, and speculative counters rising during a normal run is an error.

Settings:

- after every reload, an eight-token warm-up is excluded from measurement;
- six CPU threads, 1024 context, one slot;
- temperature 0, seed 123, `cache_prompt=false`, thinking off, at most 96 output tokens;
- n-gram match length 3, candidate block length 8;
- the order of the three prompts rotated between runs.

Model load time is not part of the measured time. The OS cache and background load were not isolated,
and test suites were also running during this experiment.

```powershell
python scripts/probe-lemonade-ngram.py --output artifacts/my-lemonade-ngram.json
```

It needs the installed services and a single ready CPU target model. It never downloads a model, and no
other chat requests should be sent during the experiment.

A `finally` block restores the original recipe options; earlier KV and prompt cache are not brought back.
A restore failure is recorded separately in the report, and the command fails.

## Results

Four samples per mode and prompt: 24 responses and 2184 output tokens in total.

| Workload | Normal median | N-gram median | Accepted / proposed with n-gram (per request) | Observed time change |
| --- | --- | --- | --- | --- |
| Repetitive sequence | 1.464 s | 1.407 s | 8 / 8 | 3.9 % faster |
| Normal explanation | 1.092 s | 1.228 s | 3 / 48 | 12.5 % slower |
| Python code | 1.310 s | 1.304 s | 12 / 45 | 0.45 % faster |

Across all runs of the same workload, the answer message (including reasoning), finish reason and output
token count matched exactly. The chat API does not expose token IDs, so no token-ID equality is claimed.

In the repetitive example, only 8 of 96 output tokens were accepted as draft tokens: a 100 % acceptance
rate does not mean the whole output was accelerated. The normal explanation produced 81 tokens, the other
two workloads 96.

This small prompt set shows no general gain.

- **Code:** the difference is negligible.
- **Repetitive prompts:** the gain cannot be treated as a product guarantee without wider measurement.

The original Lemonade settings were restored, and it was verified that the model was ready and that
JSON/SSE chat worked through the real gateway. N-gram was not enabled by default.

Raw report `artifacts/lemonade-ngram-chat-2026-12-06.json`: `completed=true`, `restored=true`. It contains
the start commands, previous settings, answers, hashes, counters and timings. The JSON report is
published in the repository; logs stay local.

## Decision

Real speculative decoding without an extra model was verified inside Lemonade. However, no automatic task
classification will be built on one positive prompt. A reliable speed gain needs representative user
workloads and more repetitions. Normal inference remains the product's default path.
