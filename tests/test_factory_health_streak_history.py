"""
The failure streak must see runs from before the 24h window.

The window fetch is bounded by `--created`, so on a pipeline that runs once a
day it returns one run. `tests/bats/test_factory_health_status.bats` hands the
classification block a run list directly and cannot notice that the older runs
were never fetched. These tests run the workflow's own `monitor_pipeline()`
against a stub `gh` that honours `--created` and `--limit`, so fetch and classification are
exercised together.
"""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "factory-health.yml"

GH_STUB = """#!/usr/bin/env bash
set -euo pipefail
while (($#)); do
  if [[ "$1" == --created ]]; then since="${2#>=}"; fi
  if [[ "$1" == --limit ]]; then limit="$2"; fi
  shift
done
echo "${since}" >> "${CALLS}"
jq --arg since "${since}" --argjson limit "${limit}" \
  '[.[] | select(.createdAt >= $since)] | sort_by(.createdAt) | reverse | .[:$limit]' "${RUNS}"
"""


def _script() -> str:
    """The step's settings and monitor_pipeline(), without the parts that file issues."""
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["monitor"]["steps"]
    run = next(step["run"] for step in steps if step.get("id") == "monitor")
    settings = run[: run.index('INTENDED_ISSUE_REPO="')]
    start = run.index("monitor_pipeline() {")
    function = run[start : run.index("\n}\n", start) + 3]
    return f"{settings}\n{function}\nmonitor_pipeline org/repo Nightly nightly.yml\n"


def _run(conclusion: str, hours_ago: int, event: str = "schedule") -> dict:
    created = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return {
        "createdAt": created.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "completed",
        "conclusion": conclusion,
        "event": event,
        "url": f"https://github.com/org/repo/actions/runs/{hours_ago}",
    }


@pytest.fixture
def monitor(tmp_path):
    def call(*runs: dict) -> tuple[dict, int, str]:
        gh = tmp_path / "gh"
        gh.write_text(GH_STUB, encoding="utf-8")
        gh.chmod(0o755)
        (tmp_path / "runs.json").write_text(json.dumps(runs), encoding="utf-8")
        calls = tmp_path / "calls"
        calls.write_text("", encoding="utf-8")
        env = {
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "RUNS": str(tmp_path / "runs.json"),
            "CALLS": str(calls),
        }
        done = subprocess.run(
            ["bash", "-c", _script()], env=env, capture_output=True, text=True, check=True
        )
        return json.loads(done.stdout), len(calls.read_text(encoding="utf-8").splitlines()), done.stderr

    return call


def test_a_daily_pipeline_failing_every_night_alerts(monitor):
    result, _, _ = monitor(_run("failure", 2), _run("failure", 26), _run("failure", 50))
    assert result["status"] == "alert"
    assert result["consecutive_failures"] == 3
    # Older runs feed the streak, never the 24h rate.
    assert result["total"] == 1


def test_one_failed_night_stays_low_sample(monitor):
    result, _, _ = monitor(_run("failure", 2), _run("success", 26), _run("failure", 50))
    assert result["status"] == "low-sample"
    assert result["consecutive_failures"] == 1


def test_pull_request_runs_do_not_hide_a_thin_sample(monitor):
    checks = [_run("success", hours, "pull_request") for hours in (3, 4, 5)]
    result, _, _ = monitor(_run("failure", 2), *checks, _run("failure", 26))
    assert result["status"] == "alert"
    assert result["total"] == 1


def test_a_full_window_is_fetched_once(monitor):
    result, calls, _ = monitor(*[_run("success", hours) for hours in (2, 3, 4)])
    assert result["status"] == "healthy"
    assert calls == 1


@pytest.mark.parametrize("streak_runs, warns", [(199, False), (200, True), (201, True)])
def test_streak_fetch_warns_at_the_cap(monitor, streak_runs, warns):
    runs = [_run("failure", 2)]
    runs.extend(_run("failure", hours) for hours in range(26, 25 + streak_runs))

    result, calls, stderr = monitor(*runs)

    assert calls == 2
    assert result["total"] == 1
    if warns:
        assert "::warning::org/repo / nightly.yml:" in stderr
        assert "failure streak history may be incomplete" in stderr
    else:
        assert stderr == ""
