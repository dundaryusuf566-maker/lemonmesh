# Experimental loopback verification protocol

> Türkçe: [verifier-protocol.tr.md](verifier-protocol.tr.md)

`lemonmesh-greedy-v1` is an HTTP interface that runs the real C++ verifier in a separate process and
listens only on `127.0.0.1`. The client supplies a candidate block as token IDs of the target tokenizer.
The separate Q2_K draft experiment is described in the [independent draft document](independent-draft.md).
It is separate from the 8081 chat gateway and is not the OpenAI chat API.

## Running it

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\build-native-verifier.ps1
$model = (Get-ChildItem "$env:LEMONMESH_DATA_ROOT\models" -Recurse -Filter 'Qwen3-0.6B-Q4_0.gguf').FullName
python -m lemonmesh verifier --model $model
```

The default address is `http://127.0.0.1:8090`, and at least 1 GiB of available RAM is required at
start-up. The worker opens its own model context, so it uses extra memory next to a running Lemonade. In
the test, the idle Lemonade model was unloaded temporarily and reloaded with the same settings at the end.
The experimental service was not left running.

Operation:

- **Options:** `--runtime`, `--worker`, `--port`, `--session-ttl` and `--log`.
- **Engine:** must be at commit `59b716523`.
- **Stopping:** Ctrl+C stops the service and its worker. No model is downloaded.

Security:

- If `LEMONMESH_VERIFIER_KEY` is set, every endpoint requires a Bearer key.
- Browser `Origin` headers are rejected.
- There is no LAN listening and no TLS.

This prototype has no global connection or thread limit yet; it is not a production server.

## Endpoints

| Method / path | Action |
|---|---|
| `GET /health` | Protocol and worker liveness; 503 if the worker is gone |
| `POST /sessions` | Tokenises the prompt and opens the single target session |
| `GET /sessions/{id}` | Current version, position, prefix digest and remaining budget |
| `POST /sessions/{id}/verify` | Verifies and commits a candidate block |
| `DELETE /sessions/{id}` | Removes the session and its receipts, and clears the real KV |

Limits:

- the JSON body is at most 32 KiB, and the UTF-8 prompt at most 2048 bytes;
- prompt tokens, the output budget and 9 reserved tokens must fit a 512-token context;
- the output budget is 1–128 tokens, and a candidate block 1–8 tokens;
- one active session is supported, and a second one gets 409.

Session open body:

```json
{"request_id":"open-1","prompt":"A computer handles a queue of requests by","max_output_tokens":16}
```

The 201 response contains `session_id`, `version: 0`, the `position` after the prompt, `prefix_sha256`,
`model_sha256`, `tokenizer_fingerprint`, `prompt_tokens`, `remaining_tokens`, `terminal`, the block limit
and the TTL.

Verify body:

```json
{
  "request_id": "block-1",
  "expected_version": 0,
  "position": 9,
  "prefix_sha256": "FROM_SESSION_RESPONSE",
  "model_sha256": "FROM_SESSION_RESPONSE",
  "tokenizer_fingerprint": "FROM_SESSION_RESPONSE",
  "draft_tokens": [1667,264,7177,315]
}
```

The position and tokens in the example are not universal; use your real session and draft values. Every
field is required, and extra fields are an error.

The response returns `accepted_draft_tokens`, `emitted_tokens` and the current session state. Emitted
tokens are the accepted prefix plus the correction or next token, with EOS and the output budget enforced.
Each new successful block increments the version by one. For the next request, use the version, position
and digest from the response.

What the identifiers cover:

- **Prefix SHA256:** covers all processed token IDs, encoded consecutively as little-endian signed int32.
- **Model digest:** the SHA256 of the GGUF file.
- **Tokenizer fingerprint:** bound to the model digest and the `add_special=1:parse_special=1:v1` options.
  It is not a universal vocabulary hash measuring compatibility between different models.

At this stage the protocol is bound to the exact target GGUF file.

## Resend rules

- **New block:** use a new `request_id` for each new block.
- **Same ID, same body:** during the active session, the recorded response is returned verbatim with no
  native decode.
- **Same ID, different body:** 409.
- **New ID with stale state:** an old version, wrong position, prefix, model or tokenizer value gets 409
  before reaching the native engine.
- **Concurrency:** the same request sent concurrently is processed once. When different requests use the
  same version, the others get 409 once one has advanced.
- **Old operations:** replaying an older operation never rolls back the current state; use GET for the
  current state. Replaying the open request also returns the first response and does not reset the model.
- **Lost response:** if a response is lost after commit, resend with the same body and ID. Do not retry
  blindly with a new ID.

Receipts live only in memory. Each operation consumes at least one token, so at most 128 records are kept.
There is no replay guarantee after a process restart, a delete or TTL expiry. The default TTL is 300 s,
counted from the last create, verify or successful replay; GET does not extend it. Expiry is checked
lazily on the next session operation, and the KV is cleared.

On a native error or the 60-second worker timeout, an unknown commit is never retried automatically; the
session is invalidated. Restart the service and open a new session. This protocol is not a durable
transaction log. Generation is limited to greedy argmax: no temperature sampling, penalties or grammar.
A client that turns the returned IDs into text is not provided yet.

## Real verification

```powershell
python scripts/check-verifier-protocol.py --model $model --output artifacts/my-loopback-check.json
```

The script opens the service on a temporary port and shuts it down at the end. It prepares candidates from
normal target output and injects wrong tokens. That makes it an oracle fixture, not an independent draft
model, and not evidence of a speed-up.

In the December 5, 2026 run, 17 real HTTP/native checks passed:

- three unique blocks were processed;
- four replays were served from cache, and seven conflicts were rejected;
- the final 16 tokens matched the normal reference.

Losing a response, concurrent replays, fetching an old response again, the output budget and real KV
clean-up were all verified.

Raw report: `artifacts/verifier-loopback-2026-12-05.json`. The protocol and HTTP error paths are also
tested with a fake backend; those tests do not replace the real native experiment. The independent Q2_K
draft experiment was completed separately. LAN, two devices and a large target model have not been
verified.
