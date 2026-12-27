"""Guard: a secret Trivy finds in an image must be visible in the build.

The SARIF upload can fail while the build carries on, so the summarize step has
to report secrets itself, and must never print the secret value.
"""

import json
import os
import subprocess
from pathlib import Path

import yaml

ACTION = Path(__file__).parent.parent / "bootc-build" / "scan-image" / "action.yml"
VALUE = "DO-NOT-PRINT"


def _summarize(tmp_path, results):
    action = yaml.safe_load(ACTION.read_text())
    step = next(s for s in action["runs"]["steps"] if s.get("id") == "summarize-cves")
    (tmp_path / "trivy-results.json").write_text(
        json.dumps({"Metadata": {"OS": {"Family": "fedora"}}, "Results": results})
    )
    output, summary = tmp_path / "output", tmp_path / "summary"
    summary.touch()
    env = {
        **os.environ,
        "IMAGE_REF": "localhost/test:latest",
        "FINDINGS_FILE": str(tmp_path / "findings.json"),
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(summary),
    }
    run = subprocess.run(
        ["bash", "-c", step["run"]], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    assert run.returncode == 0, run.stderr
    return run.stdout, output.read_text(), summary.read_text()


def _secret(target):
    return {
        "Target": target,
        "Class": "secret",
        "Secrets": [
            {
                "RuleID": "example-rule",
                "Severity": "CRITICAL",
                "Match": VALUE,
                "Code": {"Lines": [{"Content": VALUE}]},
            }
        ],
    }


def test_secret_is_reported_without_its_value(tmp_path):
    stdout, output, summary = _summarize(tmp_path, [_secret("/etc/app.env")])
    assert "::warning::1 possible secret(s) detected" in stdout
    assert "secrets-found=true" in output
    assert "| CRITICAL | `example-rule` | `/etc/app.env` |" in summary
    findings = (tmp_path / "findings.json").read_text()
    assert VALUE not in stdout + output + summary + findings


def test_file_name_from_the_image_cannot_break_out_of_its_cell(tmp_path):
    stdout, _, summary = _summarize(tmp_path, [_secret("/a`|b\n::error::x")])
    assert "::error::" not in stdout
    assert "`/a??b?::error::x`" in summary


def test_no_secret_reports_nothing(tmp_path):
    stdout, output, summary = _summarize(tmp_path, [{"Target": "x", "Class": "os-pkgs"}])
    assert "secret" not in stdout
    assert "secrets-found=false" in output
    assert summary == ""


def test_secrets_found_is_an_action_output():
    outputs = yaml.safe_load(ACTION.read_text())["outputs"]
    assert outputs["secrets-found"]["value"] == "${{ steps.summarize-cves.outputs.secrets-found }}"


def test_every_secret_gets_its_own_row(tmp_path):
    results = [_secret("/etc/app.env"), _secret("/etc/app.env")]
    stdout, _, summary = _summarize(tmp_path, results)
    assert "::warning::2 possible secret(s) detected" in stdout
    assert summary.count("| CRITICAL | `example-rule` | `/etc/app.env` |") == 2
    assert "A row that names the image or archive itself means an `ENV` line." in summary
