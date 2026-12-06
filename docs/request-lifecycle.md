# Request lifecycle (0.2.2)

> Türkçe: [request-lifecycle.tr.md](request-lifecycle.tr.md)

Each inference request now owns its HTTP/TLS connection. A per-request watchdog checks the client
connection and the time budgets every 50 ms. When a budget runs out or the client leaves, it cuts the
upstream socket with shutdown/close. That wakes any read blocked on HTTP headers or stream data, and the
capacity slot is released in the handler's `finally` block. POSTs are never replayed, redirects are not
followed, ambient proxies are not used, and TLS verification stays on.

## Separate time limits

| CLI option | Default | Scope |
| --- | --- | --- |
| `--connect-timeout` | 10 s | Upstream connection, plus the TLS handshake if any |
| `--first-token-timeout` | 60 s | First real model output after the connection is established |
| `--idle-timeout` | 30 s | Upstream body silent after the first output |
| `--total-timeout` | 300 s | The whole upstream exchange after a node slot is taken |

Values must be finite, positive and at most 3600 seconds. The total limit can also cut the others short.

Client body upload and the admission/health queue are not part of the total; they have their own
connection and queue limits.

What counts as the first output:

- An SSE role announcement or a heartbeat does not count.
- A content, reasoning or tool-call delta does.
- For a plain JSON response, the first body chunk is used, because the moment the first token inside a
  JSON body was generated cannot be observed from the network.

After the first output, any body data resets the idle timer. Even an uninterrupted heartbeat cannot
outlive the total limit.

```powershell
python -m lemonmesh serve --config config.local.toml --port 8081 --connect-timeout 10 --first-token-timeout 60 --idle-timeout 30 --total-timeout 300
```

## Client and counter behaviour

- If no response has started, an upstream timeout returns 504.
- If the response has started, no second status code and no artificial `[DONE]` are added; the connection
  is closed. Clients must treat an incomplete stream as an error.
- If the client has left, no error response is sent to it.
- `/mesh/status` includes `upstream_timeouts` and the `lifecycle` counters: connect, first_token, idle and
  total timeouts, and `client_disconnected`.
- If a request is cut for two reasons at once, the first reason is kept. Capacity is released only after
  the upstream exchange has really ended.

## Verified cases and limits

Cases tested with real local TCP fixtures:

- a server that never sends headers;
- a server that sends heartbeats without output;
- a stream that goes silent after content;
- the total limit during continuous output;
- a client that disconnects before headers, and one that disconnects mid-stream.

The checks confirmed that the upstream sees its connection closed and that capacity is released. A silent
TLS handshake was also cut by the connect limit.

82 Python tests passed, including 10 lifecycle tests. The running gateway was updated to 0.2.2, and real
Lemonade JSON/SSE was verified again with the defaults. `/mesh/status` returned the four time settings and
the cut counters. These are not OS-independent latency guarantees.

Python's operating-system DNS resolution cannot be interrupted by closing a socket. If DNS hangs, the
timeout reason is recorded, but capacity is released only after resolution returns. The configured
`127.0.0.1` address avoids this.

The HTTP handler cap and re-checking health while queued were
[added in 0.2.3](resource-limits.md), and absolute client upload budgets [in 0.2.4](upload-limits.md).
No claim of production quality is made at this stage.
