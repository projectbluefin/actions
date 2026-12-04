"""Guard: scan-image can take a reviewed Trivy ignore file, off by default.

Callers need a reviewed, dated way to silence a finding that has been shown
not to apply (projectbluefin/utah#1852). The input must default to empty so
every existing caller keeps today's scan, and both Trivy runs (SARIF and JSON)
must get the same file, or the Security tab and the auto-filed issue would
disagree about what was found.
"""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).parent.parent
ACTION = REPO_ROOT / "bootc-build" / "scan-image" / "action.yml"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "reusable-build.yml"


def _trivy_steps():
    action = yaml.safe_load(ACTION.read_text())
    steps = [
        s
        for s in action["runs"]["steps"]
        if str(s.get("uses", "")).startswith("aquasecurity/trivy-action@")
    ]
    assert len(steps) == 2, "expected the SARIF and JSON Trivy steps"
    return action, steps


def test_ignore_file_input_is_optional_and_empty_by_default():
    action, _ = _trivy_steps()
    ignore = action["inputs"]["ignore-file"]
    assert ignore.get("required", False) is False
    assert ignore["default"] == ""


def test_every_trivy_step_receives_the_ignore_file():
    _, steps = _trivy_steps()
    for step in steps:
        assert step["with"]["trivyignores"] == "${{ inputs.ignore-file }}", step["name"]


def test_reusable_build_passes_scan_ignore_file_through():
    wf = yaml.safe_load(WORKFLOW.read_text())
    # PyYAML parses the bare `on:` key as boolean True.
    trigger = wf.get("on", wf.get(True))
    inputs = trigger["workflow_call"]["inputs"]
    assert inputs["scan-ignore-file"]["default"] == ""
    assert inputs["scan-ignore-file"].get("required", False) is False

    scan_steps = [
        step
        for job in wf["jobs"].values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).endswith("/bootc-build/scan-image")
    ]
    assert scan_steps, "reusable-build.yml no longer calls scan-image"
    for step in scan_steps:
        assert step["with"]["ignore-file"] == "${{ inputs.scan-ignore-file }}"
