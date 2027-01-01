"""Protect signing and attestation retries against transient transparency log failures."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ACTION = Path(__file__).resolve().parents[1] / "bootc-build/sign-and-publish/action.yml"


def steps():
    return yaml.safe_load(ACTION.read_text())["runs"]["steps"]


def test_signing_retries_have_longer_budget():
    retries = [s for s in steps() if s.get("uses", "").startswith("nick-fields/retry@")]
    assert len(retries) == 4
    for step in retries:
        assert step["with"]["max_attempts"] == 6
        assert step["with"]["retry_wait_seconds"] == 60
        assert step["with"]["timeout_minutes"] == 5


@pytest.mark.parametrize(
    "prefix,action,condition,parameters",
    [
        ("provenance", "actions/attest-build-provenance@4d101475d8b20a2381f78447822ac1eab6504dd8", "inputs.push-attestation == 'true'", {"subject-name": "${{ inputs.image }}", "subject-digest": "${{ inputs.digest }}", "push-to-registry": True}),
        ("sbom-attest", "actions/attest@1e69f48acb82d1966a394da916b4c1698aa569d6", "inputs.generate-sbom == 'true' && inputs.push-attestation == 'true' && steps.gen-sbom.outputs.attestable == 'true'", {"subject-name": "${{ inputs.image }}", "subject-digest": "${{ inputs.digest }}", "sbom-path": "${{ steps.gen-sbom.outputs.sbom-path }}", "push-to-registry": True}),
    ],
)
def test_attestation_retry_chain(prefix, action, condition, parameters):
    all_steps = steps()
    copies = [s for s in all_steps if s.get("uses", "").startswith(action.split("@")[0] + "@")]
    assert len(copies) == 3
    for n, step in enumerate(copies, 1):
        assert step["id"] == f"{prefix}-{n}"
        assert step["uses"] == action
        assert step["with"] == parameters
        expected = condition + "".join(f" && steps.{prefix}-{i}.outcome == 'failure'" for i in range(1, n))
        assert step["if"] == expected
        assert step.get("continue-on-error", False) is (n < 3)
        if n > 1:
            wait = all_steps[all_steps.index(step) - 1]
            assert wait["if"] == expected
            assert wait["run"] == f"sleep {60 * (n - 1)}"


@pytest.mark.parametrize("failures,returncode,calls", [(0, 0, 1), (2, 0, 3), (4, 1, 4)])
def test_signature_verification_is_retried(tmp_path, failures, returncode, calls):
    script = next(s for s in steps() if s.get("name") == "Verify signature")["run"]
    log = tmp_path / "calls"
    stubs = (
        f'cosign() {{ echo "$*" >> "{log}"; [ "$(wc -l < "{log}")" -gt {failures} ]; }}\n'
        "sleep() { :; }\n"
    )
    env = {**os.environ, "IMAGE": "img", "DIGEST": "sha256:0", "CERT_IDENTITY_REGEXP": "id"}
    result = subprocess.run(["bash", "-c", stubs + script], env=env, capture_output=True, text=True)
    assert result.returncode == returncode, result.stderr
    assert len(log.read_text().splitlines()) == calls
