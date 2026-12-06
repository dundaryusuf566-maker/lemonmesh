# Draft block length adapted to the acceptance rate

> Türkçe: [adaptive-blocks.tr.md](adaptive-blocks.tr.md)

`draft-experiment --block-policy adaptive` creates a separate controller per session. The starting length
is `--block-size` (default 4), bounded to 1..8. The default policy stays `fixed`, and the experimental
policy was not added to the chat gateway automatically.

The rules apply only after a successful, verified target response:

- If accepted / proposed is below 50 %, the length is halved (rounded down, at least 1).
- If acceptance is at least 75 % on two consecutive blocks, the length grows by one (at most 8).
- For rates in between, the length is kept and the growth streak is reset.
- A block that ends on EOS or on the output budget does not update the controller.
- A generation request is always capped by the remaining output budget.

Bonus and correction tokens do not count as accepted, and the rate is computed from the tokens actually
proposed. Every block report includes `requested_block_size`, `next_block_size` and `policy_decision`.
The target's verification and KV rollback logic is unchanged. The policy is a simple acceptance
heuristic, not a time or cost optimum.

## Running it

```powershell
$target = (Get-ChildItem "$env:LEMONMESH_DATA_ROOT\models" -Recurse -Filter 'Qwen3-0.6B-Q4_0.gguf').FullName
python -m lemonmesh draft-experiment --target-model $target --draft-model "$env:LEMONMESH_DATA_ROOT\models\draft\Qwen3-0.6B-Q2_K.gguf" --block-policy adaptive --tokens 16 --output artifacts/my-adaptive.json
```

ABBA comparison (fixed, adaptive, adaptive, fixed):

```powershell
python scripts/compare-block-policies.py --target-model $target --draft-model "$env:LEMONMESH_DATA_ROOT\models\draft\Qwen3-0.6B-Q2_K.gguf" --tokens 16 --output artifacts/my-policy-comparison.json
```

The script checks that every run equals its target reference, and that the final token sequences stay
identical across runs.

- **Reporting:** each run is reported separately, and an incomplete comparison is never summarised as a
  success. The summary gives total blocks, candidates and acceptances, total time and the median per-case
  time.
- **Scope:** short runs are not enough for a broad speed-up claim. No external services are started or
  stopped.

`--serial-models` can be used for a correctness experiment that keeps a single model in memory; its times
then include model loading. The CLI never downloads a model.

## Verification status, December 6, 2026

59 Python tests passed. Seven new tests cover:

- fixed mode;
- the remaining budget, and the lower and upper bounds;
- the two-successful-blocks condition for growth;
- terminal blocks and invalid observations;
- preservation of the final output under different acceptance patterns.

These are fake-backend tests, not real-model measurements.

In the first attempts the Lemonade service was off. The first real resident comparison stopped at the
1 GiB free-RAM guard. A later single-model attempt hit the same guard before loading its first worker,
because free RAM fluctuated. Both reports say `completed: false`:
`artifacts/block-policy-2026-12-06-0-fixed.json` and `artifacts/adaptive-serial-2026-12-06.json`. These
failed starts are not counted as successes, and the RAM guard was not changed.

Each worker start needs at least 1 GiB of free RAM, and the condition must also hold when the second
model starts in a resident run.

## The completed real ABBA comparison

After the user closed unused applications, free RAM was 2,900,062,208 bytes (about 2.7 GiB). Setup:

- the Q4_0 target and the Q2_K draft were resident at the same time;
- incremental KV update on, starting block length 4, output budget 16;
- order fixed / adaptive / adaptive / fixed, with English, Python and Turkish prompts in each run;
- no external Lemonade service was started, and the experiment shut down its own workers.

All 192 output tokens across the 12 cases matched both their own target reference and the output of the
same prompt in the other runs. Each policy produced six cases and 96 output tokens.

| Measure | Fixed | Adaptive |
| --- | --- | --- |
| Blocks verified | 40 | 52 |
| Draft tokens proposed | 144 | 104 |
| Draft tokens accepted | 60 | 46 |
| Acceptance rate | 41.7 % | 44.2 % |
| Total time with draft | 4.150 s | 3.791 s |
| Median time per case | 0.743 s | 0.653 s |

Candidates dropped by 27.8 % and verification rounds rose by 30 %. Total time fell by 8.6 %. That is a
comparison against the fixed speculative policy; it does not mean faster than the target alone. In every
case, normal target generation remained faster than the draft path.

The effect depended on the prompt: the Python case averaged about 0.531 s with fixed and 0.565 s with
adaptive.

- **Sample:** two repetitions per policy, three short prompts and local HTTP; no confidence interval and
  no general speed-up claim.
- **Excluded time:** start-up and model loading are excluded from the total, and the report keeps its
  `speed_benchmark: false` flag.
- **Default:** the fixed policy remains the default.

Raw report: `artifacts/block-policy-abba-ready-2026-12-06.json` (completed=true). The four individual runs
are in the files with the same name plus `-0-fixed`, `-1-adaptive`, `-2-adaptive` and `-3-fixed`. The
next step would be longer and more varied prompts, and a decision rule that uses draft generation and
verification cost as well as the acceptance rate.
