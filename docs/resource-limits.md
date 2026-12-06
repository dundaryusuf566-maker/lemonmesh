# Connection limit and queued health (0.2.3)

> Türkçe: [resource-limits.tr.md](resource-limits.tr.md)

## HTTP connection limit

`--max-connections` sets how many HTTP handlers may run at once per listener: default 64, valid range
1..1024. The count includes connections that have not sent their HTTP headers yet, queued requests,
inference streams and status requests. A node's `max_inflight` and the FIFO `queue_capacity` are
separate limits.

When the limit is reached, no new handler or thread is created. The accept loop tries a non-blocking
503 with `Retry-After: 1`, then closes the socket. A slow reader or a TCP reset means the client is not
guaranteed to receive the full HTTP response and may see a connection error instead. Such a POST is not
retried automatically. The slot is returned when the connection ends, or when a thread fails to start.

```powershell
python -m lemonmesh serve --config config.local.toml --port 8081 --max-connections 64 --queue-capacity 8
```

`connections` in `/mesh/status` reports `active`, `limit` and `rejected`. A status request also counts as
an active handler. There is no reserved slot for management endpoints, so at full saturation they can be
refused too.

The operating system's TCP backlog, watchdog threads and processes outside Python are outside this
counter. The number of inference watchdogs is bounded by the number of active inferences. (In 0.3.0 the
listen backlog was raised from Python's default of 5 to match `--max-connections`; see
[mesh-validation.md](mesh-validation.md).)

## Model readiness while queued

If the two-second health cache goes stale while a request is queued, at most one background refresh per
pool is started. While that refresh runs, no queued request is dispatched on the old readiness data; the
waiting reason is `health`. The probe does not hold the capacity lock. Meanwhile:

- running work can still release slots;
- a waiting request can hit its own queue timeout (504);
- a waiting request is cancelled if its client leaves.

If, after the refresh, no node has the requested model ready, the request gets 503. FIFO order is kept.
`waiting_reasons.health` and `timed_out_health` were added.

Readiness is still a snapshot: a model can crash right after a probe. Inference failures never replay the
POST. (0.3.0 also treats Lemonade's `busy` state as ready; see [mesh-validation.md](mesh-validation.md).)

The first admission check and the `/mesh/status` health check are still synchronous. This change does not
add an absolute time limit covering all nodes for them, and the earlier limits of the health socket
timeout and of DNS resolution remain. Even a long queued refresh does not pile up new refresh threads.

## Verification

Six new tests:

- With two slots full, 12 extra TCP connections are refused without raising the handler count.
- A new request is accepted once those connections close.
- Invalid limits are rejected, and a slot is returned when a thread fails to start.
- No new dispatch happens when the model is removed while a request waits.
- During a slow probe, slots can still be released, the queue timeout still fires, and a single probe
  worker is used.
- During a slow probe, a client cancellation still leaves the queue.

88 Python tests passed. The new code was also verified against real Lemonade JSON/SSE through a temporary
gateway. The persistent gateway, which was idle, was updated to 0.2.3. On it, the connection limit, the
counters and JSON/SSE responses were verified again.

This is a resource-lifecycle check, not a large-scale load test or proof of production quality. Absolute
time budgets for slow header and body uploads were [added in 0.2.4](upload-limits.md). Broader validation
with code, long-context and multi-agent workloads was left for later.
