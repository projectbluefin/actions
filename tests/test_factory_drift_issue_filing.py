"""
factory-drift.yml's "File issues for drift" step must count only issues it
really opened, and must fail the run when any create failed.

On 2026-10-22, 10-29, 11-05 and 11-12 every `gh issue create` failed, yet
the step printed "Opened 3 issue(s)." and the run concluded success,
because the create was followed by `|| true` and the counter went up anyway.

The step's shell is executed for real here, with a stub `gh` on PATH and
the step's fixed /tmp paths pointed at a temporary directory.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "factory-drift.yml"

# `gh issue list` finds no existing issue. `gh issue create` fails for
# projectbluefin/broken and succeeds for every other repository.
GH_STUB = """#!/bin/sh
if [ "$2" = "list" ]; then
  exit 0
fi
if [ "$2" = "create" ]; then
  case " $* " in
    *" --repo projectbluefin/broken "*)
      echo "GraphQL: Repository was archived so is read-only (createIssue)" >&2
      exit 1
      ;;
  esac
  echo "https://github.com/projectbluefin/example/issues/1"
  exit 0
fi
exit 2
"""


@pytest.fixture(scope="module")
def filing_script() -> str:
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["detect"]["steps"]
    scripts = [s["run"] for s in steps if s.get("name") == "File issues for drift"]
    assert len(scripts) == 1, "expected exactly one 'File issues for drift' step"
    return scripts[0]


def _run(script: str, tmp_path: Path, items: list[str]) -> subprocess.CompletedProcess:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    gh = bindir / "gh"
    gh.write_text(GH_STUB)
    gh.chmod(0o755)
    (tmp_path / "drift_items.txt").write_text("".join(f"{item}\n" for item in items))
    # The step reads and writes fixed /tmp paths; point them at tmp_path.
    local_script = script.replace("/tmp/", f"{tmp_path}/")
    return subprocess.run(
        ["bash", "-c", local_script],
        env={"PATH": f"{bindir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_a_failed_create_is_not_counted_and_fails_the_step(filing_script, tmp_path):
    result = _run(filing_script, tmp_path, [
        "projectbluefin/ok|check-a|first item",
        "projectbluefin/broken|check-b|second item",
    ])
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Opened 1 issue(s)." in result.stdout
    assert "::error::Could not open drift issue" in result.stdout
    assert "in projectbluefin/broken" in result.stdout


def test_items_after_a_failure_are_still_filed(filing_script, tmp_path):
    result = _run(filing_script, tmp_path, [
        "projectbluefin/broken|check-b|first item",
        "projectbluefin/ok|check-a|second item",
    ])
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Opened 1 issue(s)." in result.stdout
    assert "https://github.com/projectbluefin/example/issues/1" in result.stdout


def test_all_creates_succeeding_keeps_the_step_green(filing_script, tmp_path):
    result = _run(filing_script, tmp_path, [
        "projectbluefin/ok|check-a|first item",
        "factory|check-c|factory-wide item",
    ])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Opened 2 issue(s)." in result.stdout
    assert "::error::" not in result.stdout
