# Draft KV update (December 6, 2026)

> Türkçe: [draft-kv-sync.tr.md](draft-kv-sync.tr.md)

The resident draft model loads the prompt at the first block. At later blocks, `SYNC`:

- keeps the common prefix of the current draft sequence and the target-approved sequence;
- deletes the differing suffix with `llama_memory_seq_rm`;
- processes only the missing tokens.

What it processes depends on the outcome:

- **On full acceptance:** the bonus token is added.
- **On rejection:** the correction is processed.
- **Only when shortening:** the last remaining token is recomputed, to refresh the next logits.
- **Same sequence:** a SYNC call with an unchanged sequence decodes nothing.
- **EOS removed:** if an EOS is removed, generation can continue.

After a native error the context is invalid and a reset is required. SYNC lives on the private worker
pipe; no new HTTP endpoint was added. Lengths are 1..511 tokens. The `decoded_tokens` counter measures
tokens sent to native decode; it is not KV transfer bytes, time, or whole-system work.

## Usage

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build-native-verifier.ps1
$target = (Get-ChildItem "$env:LEMONMESH_DATA_ROOT\models" -Recurse -Filter 'Qwen3-0.6B-Q4_0.gguf').FullName
python -m lemonmesh draft-experiment --target-model $target --draft-model "$env:LEMONMESH_DATA_ROOT\models\draft\Qwen3-0.6B-Q2_K.gguf" --tokens 16 --output artifacts/my-kv-experiment.json
```

- **Modes:** the default is `--draft-sync incremental`; use `--draft-sync reset` to compare with the old
  behaviour.
- **Serial models:** with `--serial-models` the worker has been unloaded, so there is no KV; the requested
  prefix is reloaded directly and no KV gain is reported in that mode. An old speculative suffix is never
  loaded only to be deleted.
- **Guards:** the 1 GiB RAM guard for models is unchanged. Nothing stops services or downloads models
  automatically.

## Real measurement

Both models stayed resident. The Q2_K draft and the Q4_0 target processed 20 blocks over loopback HTTP
across three prompts. The 48 generated tokens matched normal target generation exactly; 30 of 72
candidates were accepted, with no native errors.

| Prompt | Tokens processed for KV preparation | Full-reset need for the same blocks | Normal target | Total with draft |
| --- | --- | --- | --- | --- |
| English | 14 | 111 | 0.299 s | 0.804 s |
| Python | 9 | 60 | 0.269 s | 0.633 s |
| Turkish | 13 | 103 | 0.274 s | 0.993 s |
| Total | 36 | 274 | 0.841 s | 2.430 s |

How to read the token columns:

- Both include the initial prompt load.
- 274 is the sum of the prefix lengths of the observed blocks, not a measured separate reset run.
- 36 was measured from the native counters.

This preparation work dropped by 86.9 %; candidate generation and target decoding are not included in
that figure. The times are single-run diagnostic data, not a speed benchmark. The draft path is still
slower than running the target alone.

During the test the idle Lemonade model was unloaded temporarily and reloaded in `finally` with the
CPU/context 1024/parallel 1 settings, and the experiment workers were shut down. RAM availability depends
on the moment: the day before, two resident models could not start.

## Verification and an observed difference

The first test required the draft continuation to equal a full prefill exactly, and it failed. Even a no-op
SYNC on unchanged KV showed a difference in that comparison: the same weights and prefix, with a different
decode history, do not guarantee the same long continuation. The numerical cause was not isolated in this
work.

The difference was not hidden; the report keeps both token sequences. Identical draft candidates are not a
correctness requirement of the protocol, because the target's greedy verification decides the final output.

- In 21 scenarios, the final KV position and the processed token count were checked. A no-op on the same
  decode history did not change the output. 15 of 21 matched the full-reset continuation.
- Adding an EOS, generation stopping, and generation continuing after the EOS is rolled back were verified.
- 18 blocks were replayed against the previous day's recorded target answers; 13 draft blocks matched the
  earlier candidates. This replay is not a live target test.
- In a separate live target experiment, the final output of all three prompts matched the reference
  exactly.
- The earlier 30 native verification scenarios passed. Python tests cover the client switch-over and the
  fallback to a full load after a model was unloaded.

```powershell
python scripts/check-draft-sync.py --model "$env:LEMONMESH_DATA_ROOT\models\draft\Qwen3-0.6B-Q2_K.gguf" --output artifacts/my-sync-check.json
```

Raw reports:

- `artifacts/draft-kv-checked-2026-12-06.json`
- `artifacts/draft-kv-measured-2026-12-06.json`
- `artifacts/native-regression-2026-12-06.json`
- `artifacts/draft-kv-diagnostic-2026-12-06.json`: the incomplete report of the first failed comparison.
  The token difference is in the run output.

No model was downloaded.
