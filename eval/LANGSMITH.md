# LangSmith experiments

LangSmith is an optional workbench for the frozen mission pack. The committed
JSON in [`results/`](results/) stays the record; an experiment is a second view
of the same scores, never a second scorer. Nothing here runs in pull-request CI,
and the unit tests replace the LangSmith client, so CI makes no network call.

## Setup

The credential is an environment variable, read at run time and never written
to a file:

| Variable | Needed | Meaning |
|---|---|---|
| `SUAS_LANGSMITH_API_KEY` | yes | LangSmith API key (Settings, API Keys) |
| `SUAS_LANGSMITH_ENDPOINT` | no | API URL for a non-default region |

The scripts do not read `LANGSMITH_API_KEY`, so an ambient tracing setup cannot
become their credential by accident. If your key is already exported as
`LANGSMITH_API_KEY`, hand it over for one command:
`SUAS_LANGSMITH_API_KEY="$LANGSMITH_API_KEY" python3 eval/...`.

The SDK is `langsmith==0.14.12`, pinned in `backend/pyproject.toml`
(`pip install -e backend`). The eval modules import without it and explain
what to install if a client is requested.

## 1. Sync the dataset

```bash
python3 eval/sync_langsmith_dataset.py
```

The dataset is named `suas-advisory-eval-<calculator version>-<pack digest>`,
for example `suas-advisory-eval-1.10.0-` followed by the first 12 hex digits of
the sha256 of `fixtures/missions.jsonl`. A regenerated pack gets a new dataset,
so old experiments keep pointing at the fixtures they were scored on. Running
the sync twice changes nothing the second time; an example that drifted is
updated in place. Latitude and longitude are removed before the request.

## 2. Run a provider as an experiment

```bash
python3 eval/langsmith_experiment.py --provider oracle --track calculator_tool \
  --commit "$(git rev-parse HEAD)" \
  --expect eval/results/2026-11-29/oracle.calculator_tool.json

python3 eval/langsmith_experiment.py --provider constant_power --track no_tools \
  --commit "$(git rev-parse HEAD)" \
  --expect eval/results/2026-11-29/constant_power.no_tools.json
```

Any provider and track `eval/run.py` accepts works (`openai` needs the same
`SUAS_EVAL_*` variables as `run.py`). Each experiment:

- runs the provider on every dataset example through `langsmith.evaluate`,
  looking the fixture up in the committed pack by `fixture_id`;
- records four row scores (`unsafe_go`, `missed_go`, `mode_violation`,
  `invented_number`) from `langsmith_bridge.evaluator_feedback`, which calls
  `mission_scoring.score_one`;
- records six experiment scores (`total_unsafe_go`, `total_missed_go`,
  `total_mode_violation`, `total_invented_number`, `max_abs_hover_error_w`,
  `max_abs_energy_error_wh`) from the same scorer;
- carries metadata `calculator_version`, `provider`, `track`, `commit_sha`,
  `dataset` and `fixtures`.

After the run, every row is scored again locally and checked against the
feedback LangSmith recorded. With `--expect`, the command fails unless all six
numbers equal that results file. Experiment names are
`{provider}.{track}-<suffix>`; `eval/export_langsmith.py --experiment NAME`
accepts them.

## Tracing the app

Tracing the planner's LangGraph runs is a separate, deployment-level switch:
`SUAS_LANGSMITH_TRACING=true` with `SUAS_LANGSMITH_API_KEY`, off by default and
redacted (see [docs/ops.md](../docs/ops.md#tracing)). The app refuses to start
with `LANGSMITH_TRACING=true`, because LangChain's default client would send
coordinates and briefs unredacted.

## Free tier

A run sends one trace per fixture (61) plus evaluator traces. Check your plan's
monthly trace allowance before running a large provider sweep.
