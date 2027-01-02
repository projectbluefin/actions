"""Guard: scan-image can take a reviewed Trivy ignore file, off by default.

Callers need a reviewed, dated way to silence a finding that has been shown
not to apply (projectbluefin/utah#1852). The input must default to empty so
every existing caller keeps today's scan, and both Trivy runs (SARIF and JSON)
must get the same file, or the Security tab and the auto-filed issue would
disagree about what was found.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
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


# ── expiry enforcement ──────────────────────────────────────────────────────
# A suppression with no expiry never lapses, so the check must refuse it and
# the action must run that check before either Trivy step.

CHECK = ACTION.parent / "check_ignore_expiry.py"
_spec = importlib.util.spec_from_file_location("check_ignore_expiry", CHECK)
check_ignore_expiry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_ignore_expiry)


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_expiry_check_runs_before_trivy_when_ignore_file_set():
    action = yaml.safe_load(ACTION.read_text())
    steps = action["runs"]["steps"]
    check_idx = next(
        i for i, s in enumerate(steps) if "check_ignore_expiry.py" in str(s.get("run", ""))
    )
    trivy_idx = [
        i for i, s in enumerate(steps)
        if str(s.get("uses", "")).startswith("aquasecurity/trivy-action@")
    ]
    assert check_idx < min(trivy_idx)
    step = steps[check_idx]
    # No `if:` — the step must also run when ignore-file is empty, because
    # Trivy then reads ./.trivyignore by default (projectbluefin/actions#828).
    assert "if" not in step
    assert "continue-on-error" not in step
    assert step["env"]["IGNORE_FILE"] == "${{ inputs.ignore-file }}"


# ── the step's own shell script, run for real ───────────────────────────────
# With ignore-file empty, trivy-action sets no TRIVY_IGNOREFILE and Trivy uses
# its default ./.trivyignore in the working directory, so that file must get
# the same expiry check (projectbluefin/actions#828).


def _run_expiry_step(cwd, ignore_file=""):
    action = yaml.safe_load(ACTION.read_text())
    step = next(
        s for s in action["runs"]["steps"] if "check_ignore_expiry.py" in str(s.get("run", ""))
    )
    env = {"PATH": "/usr/bin:/bin", "ACTION_PATH": str(ACTION.parent), "IGNORE_FILE": ignore_file}
    return subprocess.run(
        ["bash", "-c", step["run"]], cwd=cwd, env=env, capture_output=True, text=True
    )


def test_step_passes_with_no_input_and_no_default_file(tmp_path):
    result = _run_expiry_step(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_step_checks_default_trivyignore_when_input_empty(tmp_path):
    _write(tmp_path, ".trivyignore", "CVE-2024-0001\n")
    result = _run_expiry_step(tmp_path)
    assert result.returncode != 0
    assert "CVE-2024-0001" in result.stdout + result.stderr


def test_step_accepts_dated_default_trivyignore(tmp_path):
    _write(tmp_path, ".trivyignore", "# reviewed\nCVE-2024-0001 exp:2027-01-31\n")
    result = _run_expiry_step(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_step_checks_the_input_not_the_default_when_input_set(tmp_path):
    # An explicit ignore-file replaces Trivy's default, so only it is checked.
    _write(tmp_path, ".trivyignore", "CVE-2024-0001\n")
    _write(tmp_path, "reviewed.trivyignore", "CVE-2024-0002 exp:2027-01-31\n")
    result = _run_expiry_step(tmp_path, "reviewed.trivyignore")
    assert result.returncode == 0, result.stdout + result.stderr


def test_plain_entries_with_expiry_pass(tmp_path):
    f = _write(tmp_path, ".trivyignore", "# reviewed\n\nCVE-2024-0001 exp:2027-01-31\n")
    assert check_ignore_expiry.check(str(f)) == []


def test_plain_entry_without_expiry_fails(tmp_path):
    f = _write(tmp_path, ".trivyignore", "CVE-2024-0001 exp:2027-01-31\nCVE-2024-0002\n")
    errors = check_ignore_expiry.check(str(f))
    assert len(errors) == 1 and "CVE-2024-0002" in errors[0]


def test_plain_entry_with_bad_date_fails(tmp_path):
    f = _write(tmp_path, ".trivyignore", "CVE-2024-0001 exp:2027-13-01\n")
    assert check_ignore_expiry.check(str(f))


@pytest.mark.parametrize("date", ["20270131", "2027-W05-1", "2027-1-31", "2027-01-31T00:00:00"])
def test_plain_entry_with_non_trivy_date_form_fails(tmp_path, date):
    f = _write(tmp_path, ".trivyignore", f"CVE-2024-0001 exp:{date}\n")
    assert check_ignore_expiry.check(str(f))


def test_yaml_entry_with_non_trivy_date_form_fails(tmp_path):
    f = _write(
        tmp_path,
        ".trivyignore.yaml",
        "vulnerabilities:\n  - id: CVE-2024-0001\n    expired_at: '20270131'\n",
    )
    assert check_ignore_expiry.check(str(f))


def test_yaml_entries_with_expired_at_pass(tmp_path):
    f = _write(
        tmp_path,
        ".trivyignore.yaml",
        "vulnerabilities:\n"
        "  - id: CVE-2024-0001\n"
        "    statement: not reachable\n"
        "    expired_at: 2027-01-31\n"
        "secrets:\n",
    )
    assert check_ignore_expiry.check(str(f)) == []


def test_yaml_entry_without_expired_at_fails(tmp_path):
    f = _write(
        tmp_path,
        ".trivyignore.yaml",
        "vulnerabilities:\n"
        "  - id: CVE-2024-0001\n"
        "    expired_at: 2027-01-31\n"
        "  - id: CVE-2024-0002\n"
        "    paths: [usr/lib/foo]\n",
    )
    errors = check_ignore_expiry.check(str(f))
    assert len(errors) == 1 and "CVE-2024-0002" in errors[0]


def test_missing_file_fails(tmp_path):
    assert check_ignore_expiry.check(str(tmp_path / "nope")) != []


def test_comma_separated_files_are_all_checked(tmp_path):
    good = _write(tmp_path, "a.trivyignore", "CVE-2024-0001 exp:2027-01-31\n")
    bad = _write(tmp_path, "b.trivyignore", "CVE-2024-0002\n")
    assert len(check_ignore_expiry.check(f"{good},{bad}")) == 1


def test_cli_exits_nonzero_on_missing_expiry(tmp_path):
    f = _write(tmp_path, ".trivyignore", "CVE-2024-0002\n")
    result = subprocess.run(
        [sys.executable, str(CHECK), str(f)], capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "::error::" in result.stdout
