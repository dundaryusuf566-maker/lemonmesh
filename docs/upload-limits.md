# Client upload limits (0.2.4)

> Türkçe: [upload-limits.tr.md](upload-limits.tr.md)

A client holding an HTTP handler slot can no longer keep the socket wait alive forever by trickling data.
The request line and headers, and the POST body, are read under separate **absolute time budgets**.

- Each low-level read uses only the time left in its budget.
- A buffer keeps header and body bytes that arrive in the same TCP segment.

| Option | Default | Starts and ends |
| --- | --- | --- |
| `--header-timeout` | 10 s | From handler setup until the request line and headers are complete |
| `--body-timeout` | 30 s | From the end of the headers until the POST body is complete |

Values are finite, positive and at most 3600 s.

- **Header budget:** connections that never send a first byte are subject to it as well.
- **Body budget:** when the headers end, a separate budget starts for the body.
- **After the body:** the upload budgets are switched off once the body is complete, and the
  [queue and upstream limits](request-lifecycle.md) apply from there.

Waiting in the operating system's TCP backlog before a handler starts is not covered.

```powershell
python -m lemonmesh serve --config config.local.toml --port 8081 --header-timeout 10 --body-timeout 30
```

## Errors and counters

- If the header budget runs out, the connection is closed. A 408 for incomplete headers is not
  guaranteed; the client sees the connection close.
- If the body of a POST with complete headers times out, the gateway returns 408 and closes the
  connection. If the client has gone, the response may not arrive.
- An incomplete body never takes node capacity, never holds a queue place, and is never sent upstream.
  The handler slot is returned on close.
- More than one or a missing Content-Length is rejected with 400. Chunked request bodies are not
  supported. The 1 MiB body cap is unchanged.
- In `/mesh/status`, the `upload_timeouts` settings and the `uploads.header_timeout` and
  `uploads.body_timeout` counters make the behaviour visible.

## Verification

Six new tests cover:

- a client that never sends headers;
- clients that trickle headers or body in tiny pieces;
- headers and body in a single packet;
- duplicate Content-Length;
- invalid time settings.

They check that slots are freed again and that upload failures never enter the admission queue. Real
Lemonade JSON/SSE was verified with the new reader through a temporary gateway. 94 Python tests passed.

The running gateway was updated to 0.2.4. The status endpoint reported the 10 s and 30 s settings and the
upload counters, and real JSON/SSE chat was verified again.

This step bounds how long connections can be held in the upload phase. Not added:

- per-source-IP rate limiting;
- reserved management capacity;
- a single absolute budget spanning the whole admission and health phase.
