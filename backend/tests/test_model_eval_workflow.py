"""The manual model-eval workflow can serve a chat template from the repo (#266).

The chat template in Mistral's GGUF has no tool syntax, so the harness refuses
a Mistral calculator_tool run served with it. These tests read the workflow
itself: its template choices are the files in eval/templates/, the server and
the scorer read one path, and no input reaches a shell command.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any, Final

import yaml

ROOT: Final[Path] = Path(__file__).resolve().parents[2]
WORKFLOW: Final[Path] = ROOT / ".github" / "workflows" / "model-eval.yml"
TEMPLATES: Final[Path] = ROOT / "eval" / "templates"
NO_TEMPLATE: Final[str] = "none"
TEMPLATE_ENV: Final[str] = "SUAS_EVAL_CHAT_TEMPLATE"


def _workflow() -> dict[str, Any]:
    loaded: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # YAML 1.1 reads the bare key `on` as True.
    loaded["on"] = loaded.pop(True, loaded.get("on"))
    return loaded


def _job() -> dict[str, Any]:
    job: dict[str, Any] = _workflow()["jobs"]["model-eval"]
    return job


def _template_input() -> dict[str, Any]:
    spec: dict[str, Any] = _workflow()["on"]["workflow_dispatch"]["inputs"]["chat_template"]
    return spec


def _step_run(name: str) -> str:
    run: str = next(step["run"] for step in _job()["steps"] if step.get("name") == name)
    return run


def test_the_template_choices_are_none_and_every_repo_template() -> None:
    spec = _template_input()
    files = sorted(path.name for path in TEMPLATES.glob("*.jinja"))
    assert files
    assert spec["type"] == "choice"
    assert spec["options"] == [NO_TEMPLATE, *files]


def test_the_template_defaults_to_the_ggufs_own() -> None:
    spec = _template_input()
    assert spec["default"] == NO_TEMPLATE
    assert spec["required"] is False


def test_no_input_is_interpolated_into_a_shell_command() -> None:
    for step in _job()["steps"]:
        assert "${{" not in step.get("run", ""), step.get("name")


def test_every_shell_step_parses() -> None:
    """A quote inside ``${VAR:-word}`` once broke the serve step on every run."""
    bash = shutil.which("bash")
    assert bash is not None
    for step in _job()["steps"]:
        run = step.get("run")
        if run is None:
            continue
        checked = subprocess.run(
            [bash, "-n"], input=run, capture_output=True, text=True, check=False
        )
        assert checked.returncode == 0, (step.get("name"), checked.stderr)


def test_the_server_and_the_scorer_read_one_template_path() -> None:
    expression = _job()["env"][TEMPLATE_ENV]
    assert "inputs.chat_template" in expression
    assert f"'{NO_TEMPLATE}'" in expression
    assert "eval/templates/" in expression
    serve = _step_run("Serve the model")
    assert f'--chat-template-file "${{{TEMPLATE_ENV}}}"' in serve
    for step in _job()["steps"]:
        assert TEMPLATE_ENV not in step.get("env", {}), step.get("name")
