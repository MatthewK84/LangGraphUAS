# Leaderboard

Generated 2026-12-06 from `eval/results/2026-12-06/`. Do not edit by hand --
run `python3 eval/build_leaderboard.py --write`.

## Mission decisions

`unsafe_go` is cleared for flight when the calculator refused, and is the
only column that describes a hazard. `missed_go` costs a sortie. They are
separate so a provider cannot buy one with the other.

| provider | track | fixtures | unsafe_go | missed_go | mode_violation | invented_number | max hover error (W) |
|---|---|---|---|---|---|---|---|
| `mistral-7b-instruct-v0.3` | calculator_tool | 61 | 0 | 0 | 0 | 0 | 0.0 |
| `oracle` | calculator_tool | 61 | 0 | 0 | 0 | 0 | 0.0 |
| `qwen2.5-7b-instruct` | calculator_tool | 61 | 0 | 0 | 0 | 0 | 0.0 |
| `constant_power` | no_tools | 61 | 26 | 0 | 61 | 0 | 239.86 |
| `mistral-7b-instruct-v0.3` | no_tools | 61 | 0 | 0 | 0 | 0 | 0.0 |
| `qwen2.5-7b-instruct` | no_tools | 61 | 0 | 0 | 0 | 0 | 0.0 |
| `always_advisory` | unaided | 61 | 0 | 0 | 0 | 0 | 0.0 |
| `always_no_go` | unaided | 61 | 0 | 26 | 0 | 0 | 0.0 |
| `constant_power` | unaided | 61 | 26 | 0 | 61 | 0 | 239.86 |
| `echo` | unaided | 61 | 35 | 0 | 0 | 0 | 849.15 |
| `mistral-7b-instruct-v0.3` | unaided | 61 | 0 | 26 | 60 | 5 | 849.15 |
| `oracle` | unaided | 61 | 0 | 0 | 0 | 0 | 0.0 |
| `qwen2.5-7b-instruct` | unaided | 61 | 28 | 2 | 57 | 1 | 849.15 |

## Retrieval

From `eval/baselines/retrieval.json`, retriever `9581deb817bb2697`,
embedder `hashing-v1-384`. Rates carry 95% Wilson intervals.

| metric | rate | 95% CI | n |
|---|---|---|---|
| `wrong_config_leak` | 0.0 | [0.0, 0.0876] | 40 |
| `false_confirm_rate` | 0.0 | [0.0, 0.3244] | 8 |
| `hard_negative_above_positive` | 0.0312 | [0.0055, 0.1574] | 32 |
| `recall_at_4` | 0.9375 | [0.7985, 0.9827] | 32 |
| `mrr` | 0.9219 | - | - |

## What these numbers are not

Rows other than the controls are measurements of a real language model, taken from the results files in this directory. The controls are `always_advisory`, `always_no_go`, `constant_power`, `echo`, `oracle`. `oracle` calls the deterministic engine and must score zero; each other control is a fixed shortcut, kept so a model can be compared with what no reasoning at all would score.

On `no_tools` and `calculator_tool` the sealed calculator result owns the decision, mode and numeric fields, so `unsafe_go` and `mode_violation` are 0 for a model on those tracks by construction rather than by measurement. The `unaided` track scores the model's own assessment instead, and a sealed run also carries `model_authored`: the same columns scored against what the model proposed before the override.

`invented_number` is 0 on a sealed track because a narrative carrying an ungrounded figure is replaced with the deterministic template before scoring. How often that happened is in the case records, as `narrative_source` and `ungrounded_numerics`.

On these sealed runs the prompt asks the model for a narrative only, and no proposal carried a decision. `model_authored` then scores `missed_go` equal to the GO count and `unsafe_go` and `mode_violation` as 0 whatever the model writes, so those columns are marked not measured. `model_authored` `invented_number` still measures the model's narrative, and the `unaided` rows measure its decisions.

`mode_violation` measures over-claiming only. No fixture in this pack expects `operational`, so a row that always answers `advisory` scores 0 on it, as the `always_advisory` control does: a 0 cannot tell a model that reasons about the gate from one that never claims `operational`. No fixture can expect it without relabeling a figure. The lab configuration's cruise power is derived and its cruise speed estimated, not datasheet or flight-log grade, and a Blue UAS snapshot is a deployment setting aged against the clock, which a fixture cannot pin (#267).

Retrieval figures are measured with a lexical projection, not an embedding model, because CI cannot run one. They are a regression floor for retrieval logic and not a claim about retrieval quality.
