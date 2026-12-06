# Core hardening (0.2.1)

> Türkçe: [core-hardening.tr.md](core-hardening.tr.md)

## Fixes

**Service liveness and model readiness are now separate.**

- **Before:** the node counted as available for every configured model as soon as `/health` returned
  HTTP 200.
- **Now:** with `health_mode="lemonade"`, the only entries from `all_models_loaded` that count are those
  whose model name matches and that have `loaded=true`, `backend_alive=true` and `backend_health="ready"`.
  0.3.0 also accepts `"busy"`; see [mesh-validation.md](mesh-validation.md).
- **Bad health replies:** a missing, malformed or oversized health response never counts as ready.
- **Per model:** if model A is ready on a node and model B is not, requests for B are not sent on the
  strength of A's state.

If the model is missing or still loading, the request gets 503. No automatic cold load is triggered,
which also prevents unexpected model loads under RAM pressure; the launcher preloads the model.

- `/mesh/status` now includes `ready_models`, `health_mode` and `health_error`.
- `/health` reports liveness. `/ready` reports whether at least one model is ready; it does not
  guarantee free capacity or RAM.
- `/v1/models` remains the configured model list.
- For other OpenAI-compatible servers the default `basic` behaviour is kept. The example config and this
  PC's local config use `lemonade`.

**A half-finished SSE stream no longer counts as success.**

- **Before:** an upstream EOF was treated as successful completion.
- **Tracking:** the new tracker follows fragmented packets, CRLF lines, comments and multi-line `data`
  events, and requires a complete `[DONE]` event.
- **Failures:** a JSON error event, a malformed event, an event over 1 MiB and an early EOF all count as
  failures. For a normal response with Content-Length, a short body is a failure too.
- **Forwarding:** bytes are passed to the client unchanged. A stream that has already started gets no
  second HTTP status and no artificial completion.
- **Capacity:** released in `finally`. A POST is never resent to another node.

Client disconnects are checked between incoming stream chunks, and upstream EOF is no longer awaited after
`[DONE]`. A completely silent upstream could still block `read1`; this release did **not** guarantee fast
cancellation in every case. That came in [0.2.2](request-lifecycle.md).

## Verification

72 Python tests passed. The new checks cover:

- a missing model, a wrong model and a dead backend;
- a transition from ready to unloaded, and missing metadata;
- fragmented SSE, a missing DONE, an error event and the event size cap;
- capacity reuse after a half-finished stream.

Test backends are not presented as real-model evidence.

The new code was verified against real Lemonade JSON/SSE through a temporary gateway. The idle project
gateway was then restarted on 0.2.1 without stopping Lemonade or the model. `/health` reported version
0.2.1, and `/ready` reported Qwen3-0.6B-GGUF as the ready model. JSON/SSE checks passed again through the
running gateway on port 8081.

## Conditions that were still open at the time

- **Fast cancellation:** fast cancellation while waiting on a silent upstream or on headers, with separate
  connect, first-token, idle and total budgets, was [completed in 0.2.2](request-lifecycle.md).
  Operating-system DNS resolution cannot be interrupted; that is a separate limit.
- **Handler cap:** a per-listener HTTP handler cap and health refresh while queued were
  [completed in 0.2.3](resource-limits.md). There is still no reserved slot for management endpoints and
  no total time budget for the first health check. Readiness is a snapshot, not a promise that the next
  inference will succeed.
- **Workloads:** error, cancellation and pressure tests with long-context, code and multi-agent workloads.
  The first [real workload checks](workload-validation.md) were completed; long-running load validation
  beyond 705-token inputs and four concurrent chats remains open.
- **Compatibility:** checks on two devices and on other Lemonade versions. Two-node checks on one laptop
  were added in 0.3.0; see [mesh-validation.md](mesh-validation.md).
- **JSON responses:** schema and correctness checks for plain JSON responses, and total response size limits.

This stage was a reliability fix. It claims no gain in tokens/s or in model answer quality.
