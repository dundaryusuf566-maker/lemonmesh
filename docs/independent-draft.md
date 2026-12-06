# Independent draft model experiment

> Türkçe: [independent-draft.tr.md](independent-draft.tr.md)

Target: Qwen3-0.6B Q4_0. Draft: Qwen3-0.6B Q2_K. The two use different quantised weights and separate model
contexts, with the same parameter count. Candidates are not taken from the target reference: the Q2_K model
produces its own argmax output. The target's normal generation is used only at the end, for the
correctness comparison.

This is not a small-draft / large-target experiment, nor a two-device one. It is not integrated with the
8081 chat gateway. It returns greedy token IDs; the chat template, text detokenisation and probabilistic
sampling are not part of it.

## Running it

First build the worker with `scripts/build-native-verifier.ps1`.

```powershell
$target = (Get-ChildItem "$env:LEMONMESH_DATA_ROOT\models" -Recurse -Filter 'Qwen3-0.6B-Q4_0.gguf').FullName
python -m lemonmesh draft-experiment --target-model $target --draft-model "$env:LEMONMESH_DATA_ROOT\models\draft\Qwen3-0.6B-Q2_K.gguf" --serial-models --tokens 16 --output artifacts/my-independent-draft.json
```

Arguments:

- An existing output file is never overwritten.
- `--prompt` is repeatable; the three default prompts are English, Python and Turkish examples.
- `--block-size` takes 1..8 and `--tokens` takes 1..128.
- No model or runtime is downloaded automatically.

At least 1 GiB of available RAM is required before each model load. On this PC the Lemonade model was
confirmed idle and unloaded for the duration of the test, then reloaded in `finally` with the
CPU/context 1024/parallel 1 settings. The CLI does not manage that service itself. If the memory check
fails, it does not load the model.

`--serial-models` keeps a single model in memory. At each role switch, the previous worker exits, the new
one loads, and the committed token sequence is re-processed. Loading both models at once hit the RAM guard
in this run. Without the flag, two resident workers are used; that path could not be verified end to end
on this PC at the time.

## Compatibility and state handling

All `tokenizer.*` fields in the GGUF v3 metadata are compared, types and values included; key order does
not matter. If anything differs, token IDs are not shared. This is deliberately strict: metadata that
differs but might still be compatible is rejected too. The runtime commit is pinned to `59b716523` and the
tokenizer options to add_special/parse_special=true. The real token sequence of the first prompt is also
compared.

This metadata signature is separate from the HTTP protocol's `tokenizer_fingerprint`, which is bound to
the target file. Every verification request carries the model and tokenizer identity the target reported.
The client checks the response's request and session IDs, version, position, accepted prefix and
remaining budget.

In the December 5 version, the draft context is rebuilt from the target-approved prefix at every block,
and a rejected draft suffix is never carried into the next block. The HTTP session is deleted on success
or failure, and the experiment's workers and temporary loopback server are shut down. The model-swapping
pool exists only for this sequential experiment and is not offered to concurrent clients.

## Result, December 5, 2026

| Prompt | Output match | Accepted / proposed | Target, normal | Total with draft |
| --- | --- | --- | --- | --- |
| English queue explanation | 16/16 tokens | 10/22 | 0.615 s | 14.447 s |
| Python fibonacci | 16/16 tokens | 13/15 | 0.259 s | 9.110 s |
| Capital of Türkiye | 16/16 tokens | 9/32 | 0.278 s | 18.487 s |

In total: 18 blocks, 32 of 69 accepted (46.4 %), 37 model loads, zero native errors. These times are
single-run diagnostic data; ordering, cache, model loading and re-prefill costs were not separated. There
is no speed-up. The concurrent-load attempt that failed the RAM guard is not counted as a success.

Raw reports: `artifacts/draft-serial-2026-12-05.json`, and `artifacts/draft-independent-2026-12-05.json`
for the failed start. 51 tests passed in the Python suite at the time. The new tests cover acceptance,
rejection, re-matching after a correction, EOS, a malformed response, a tokenizer mismatch and keeping a
single model resident. They are separate from the real GGUF experiment.

## Model source

[Unsloth Qwen3-0.6B GGUF, pinned revision](https://huggingface.co/unsloth/Qwen3-0.6B-GGUF/tree/50968a4468ef4233ed78cd7c3de230dd1d61a56b).
Draft: `Qwen3-0.6B-Q2_K.gguf`, 296,238,784 bytes, kept in the local data folder (not in git).

SHA256:

```text
target: 33bcc57074ec7b6eada5a90651ee546ec0c2b271002c22baf9f1b2dd1e8f75cb
draft:  26d035ea15c4a2853e8d20ffc56a76f6164e17dbb6c9e532c5766700c404519d
tokenizer metadata: 81f45c2c698879f9960cf8a8156cbc79dcc21dae65558d16b0378aeb596676e7
```

On December 6 the [KV suffix update](draft-kv-sync.md) was completed and is used by default in resident
mode. The December 5 report above is the older full-prefill run. A real speed assessment needs repeated
comparisons.
