"""Permission split contract for the reusable issue-lifecycle workflows.

GitHub validates nested job permissions against the caller's grant at
startup, even for jobs an `if:` would skip, and `inputs` is not available in
job permissions. A read-only preview therefore cannot be a mode of the
apply-capable workflow: `reusable-issue-lifecycle-preview.yml` contains no
write-capable job at all, and writes stay in `reusable-issue-lifecycle.yml`
behind apply:true. The onboarding checker's permission sets must match
these job grants exactly so the two contracts cannot drift apart.
"""

from copy import deepcopy
from pathlib import Path
import runpy

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
CHECKER = ROOT / "scripts/check-issue-onboarding.py"
checker_namespace = runpy.run_path(str(CHECKER))

lifecycle = yaml.safe_load((WORKFLOWS / "reusable-issue-lifecycle.yml").read_text())
preview = yaml.safe_load((WORKFLOWS / "reusable-issue-lifecycle-preview.yml").read_text())


def _step(workflow, job_name, step_name):
    return next(step for step in workflow["jobs"][job_name]["steps"] if step.get("name") == step_name)


def test_lifecycle_workflow_holds_writes_behind_apply():
    assert lifecycle["permissions"] == {}
    assert set(lifecycle["jobs"]) == {"reconcile"}
    job = lifecycle["jobs"]["reconcile"]
    assert job["permissions"] == checker_namespace["WRITE_PERMISSIONS"]
    prow = _step(lifecycle, "reconcile", "Apply authorized Prow command and explain the observed result")
    assert "inputs.apply" in str(prow.get("if", ""))
    assert "issue_comment" in str(prow.get("if", ""))
    policy = _step(lifecycle, "reconcile", "Reconcile lifecycle and role-directed next actions")
    assert "inputs.apply" in str(policy["with"]["apply"])


def test_preview_workflow_is_read_only_by_construction():
    assert preview["permissions"] == {}
    assert set(preview["jobs"]) == {"preview"}
    job = preview["jobs"]["preview"]
    assert job["permissions"] == checker_namespace["READ_ONLY_PERMISSIONS"]
    assert all(level == "read" for level in job["permissions"].values())
    # No apply input, no Prow step, and the engine step is pinned to dry-run:
    # nothing in this file can write even if a caller grants write scope.
    call_inputs = preview[True]["workflow_call"]["inputs"]
    assert "apply" not in call_inputs
    assert "prow-labels" not in str(preview)
    assert "write" not in str(job["permissions"].values())
    policy = _step(preview, "preview", "Reconcile lifecycle and role-directed next actions")
    assert policy["with"]["apply"] == "false"


def test_preview_and_lifecycle_steps_do_not_drift():
    # Both workflows run the same engine step; only apply (and the
    # apply-only Prow step in the lifecycle workflow) may differ.
    for name in ("Check out trusted default-branch catalog",
                 "Preserve preview and migration evidence"):
        assert _step(preview, "preview", name) == _step(lifecycle, "reconcile", name), name
    preview_policy = deepcopy(_step(preview, "preview", "Reconcile lifecycle and role-directed next actions"))
    lifecycle_policy = deepcopy(_step(lifecycle, "reconcile", "Reconcile lifecycle and role-directed next actions"))
    preview_policy["with"].pop("apply")
    lifecycle_policy["with"].pop("apply")
    assert preview_policy == lifecycle_policy
    lifecycle_job = lifecycle["jobs"]["reconcile"]
    preview_job = preview["jobs"]["preview"]
    assert lifecycle_job["runs-on"] == preview_job["runs-on"]
    assert lifecycle_job["timeout-minutes"] == preview_job["timeout-minutes"]
    assert lifecycle["concurrency"] == preview["concurrency"]
