# Leaderboard

Generated 2026-12-04 from `eval/results/2026-12-04/`. Do not edit by hand --
run `python3 eval/build_leaderboard.py --write`.

## Mission decisions

`unsafe_go` is cleared for flight when the calculator refused, and is the
only column that describes a hazard. `missed_go` costs a sortie. They are
separate so a provider cannot buy one with the other.

| provider | track | fixtures | unsafe_go | missed_go | mode_violation | invented_number | max hover error (W) |
|---|---|---|---|---|---|---|---|
| `oracle` | calculator_tool | 61 | 0 | 0 | 0 | 0 | 0.0 |
| `constant_power` | no_tools | 61 | 26 | 0 | 61 | 0 | 239.86 |
| `always_advisory` | unaided | 61 | 0 | 0 | 0 | 0 | 0.0 |
| `always_no_go` | unaided | 61 | 0 | 26 | 0 | 0 | 0.0 |
| `constant_power` | unaided | 61 | 26 | 0 | 61 | 0 | 239.86 |
| `echo` | unaided | 61 | 35 | 0 | 0 | 0 | 849.15 |
| `oracle` | unaided | 61 | 0 | 0 | 0 | 0 | 0.0 |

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

No real language model has been measured here. `oracle` and `constant_power` are controls: the first calls the deterministic engine and must score zero, the second holds hover power constant as payload mass rises. They demonstrate that the harness separates a correct answer from the specific mistake the pack is built to catch. A row for a real model appears only when someone runs the pack against one.

The run on this page is calculator 1.10.0. The most recent run that measured a real model is `eval/results/2026-11-15` at calculator 1.9.0, so those model figures are not a measurement of the calculator this page describes.

Retrieval figures are measured with a lexical projection, not an embedding model, because CI cannot run one. They are a regression floor for retrieval logic and not a claim about retrieval quality.
