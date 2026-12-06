# Real workload scenarios (December 6, 2026)

> Türkçe: [workload-validation.tr.md](workload-validation.tr.md)

**Setup:** LemonMesh 0.2.4, Lemonade 2026.50.5, Qwen3-0.6B Q4_0 on the CPU, loaded context 1024. The model
and its settings were not changed.

`scripts/validate-workloads.py` keeps the gateway's transport and reliability checks separate from the
narrow correctness checks on the model's answers. It produces no general model quality score.

```powershell
python scripts/validate-workloads.py --output artifacts/my-workloads.json
```

It needs running services, an empty queue and a single ready target model; run it without other load.

- **Safety:** no model is downloaded, and Python code produced by the model is never executed. An
  existing output file is never overwritten.
- **Report:** `transport_passed` and `quality_passed` are stored separately, so a quality failure is not
  hidden by a transport success.
- **Exit code:** reflects the transport checks.

## Results

| Scenario | Input tokens | Output tokens | Result |
| --- | --- | --- | --- |
| Generate an `add(a,b)` function | 42 | 17 | Same AST as expected; direct and gateway answers equal |
| Document with 8 records | 145 | 6 | Code of the middle record correct; both paths equal |
| Document with 24 records | 369 | 6 | Code of the middle record correct; both paths equal |
| Document with 48 records | 705 | 6 | Code of the middle record correct; both paths equal |
| Document with 400 records, over the context window | 5633 | n/a | 400 on both paths; chat succeeded again afterwards |
| Four concurrent independent chats | Separate system/user messages | Separate short answers | All four complete SSE streams; each returned its own marker |

The code check tests only structural equivalence with `def add(a,b): return a+b`. Imports, extra code or
a wrong operation count as failures. The code is never `exec`'d or `eval`'d. This is not a benchmark of
general coding ability or of safe code generation.

The document checks find one record inside synthetic text. They are not RAG, document indexing, PDF
reading or long-context support. The largest successful input was 705 tokens. The model's theoretical
context capacity is not confused with the 1024-token setting loaded on this device.

**Four concurrent clients:**

- Three requests entered the FIFO queue and all three were admitted. The timeout and `queue_full`
  counters did not move.
- Admission times were about 0.4, 250, 524 and 745 ms. Completion order need not follow client number.
- Each answer contained only its own marker; no other client's marker was observed.
- At the end, `inflight=0` and queue `depth=0`.

This is concurrency of independent chats, not a planning or tool-using multi-agent framework.

In total there were 15 API calls: four direct/gateway pairs, two context-overflow requests, one recovery
request and four concurrent chats. 10 transport checks and 6 narrow answer checks passed, using both JSON
and SSE. It was a single run, so it promises no speed-up and no load capacity. 97 Python tests passed,
including three new tests of the evaluation functions.

## Limits it exposed, and what happened to them

- **Overflow error:** on context overflow the gateway returned a generic `Upstream rejected request`.
  **Fixed in 0.2.5.** The gateway now returns an OpenAI-compatible error with `code:
  context_length_exceeded`, `param: messages` and `lemonmesh.context_window / prompt_tokens /
  overflow_tokens`, and does not count the node as failed. `validate-workloads.py` checks this with
  `overflow_error_code_preserved`.
- **Long documents:** these need the context budget to be visible in advance, or the document split on
  the application side. **0.3.0** added pre-flight context budgeting and routing to a node whose window
  fits. Automatic splitting is still not done.
- **Answer quality:** passing small tasks does not make a 0.6B model's general answer quality good.
- **Load:** a single short run with four clients is not evidence of long-running load or stability.

Raw report: `artifacts/workloads-2026-12-06.json`, with `completed`, `transport_passed` and
`quality_passed` all true. Full answers, usage counters and before/after status snapshots are stored.

**Re-run on the Ryzen 7 6800H with 0.2.5** (`artifacts/workloads-0.2.5.json`): 11 of 11 transport checks
and 6 of 6 answer checks passed. That includes `overflow_error_code_preserved`: the 5633-token document
came back as `context_length_exceeded` with `context_window: 1024` and `overflow_tokens: 4609`.
