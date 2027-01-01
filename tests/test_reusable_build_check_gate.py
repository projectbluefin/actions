"""Guard: the reusable-build.yml `check` job fails when preflight fails.

Consumers require `check` as a merge gate. A failed preflight skips
build_container, and `check` accepts a skipped result, so `check` must also
look at preflight or it reports success for a build that never ran.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "reusable-build.yml"


def _check_job():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["check"]


@pytest.mark.parametrize(
    ("results", "passes"),
    [
        ({"preflight": "success", "build_container": "success"}, True),
        ({"preflight": "failure", "build_container": "skipped"}, False),
        ({"preflight": "cancelled", "build_container": "skipped"}, False),
        ({"preflight": "success", "build_container": "failure"}, False),
    ],
)
def test_check_reports_the_real_build_result(results, passes):
    job = _check_job()
    # GitHub only exposes the jobs listed in `needs` to toJson(needs).
    needs = {name: {"result": results[name]} for name in job["needs"]}
    proc = subprocess.run(
        ["bash", "-e", "-c", job["steps"][0]["run"]],
        env={**os.environ, "JOBS": json.dumps(needs)},
        capture_output=True,
        text=True,
    )
    assert (proc.returncode == 0) is passes, proc.stdout + proc.stderr
