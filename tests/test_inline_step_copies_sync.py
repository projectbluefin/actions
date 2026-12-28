"""Bats copies of inline action steps must stay byte-identical to the actions.

Six bats suites test inline `run:` blocks of composite actions by copying
each block into a quoted heredoc, and their headers call the copies verbatim:

* `test_preflight.bats`              -> bootc-build/preflight/action.yml
* `test_validate_pr_title.bats`      -> .github/actions/validate-pr-title/action.yml
* `test_discord_release_notify.bats` -> .github/actions/discord-release-notify/action.yml
* `test_setup_runner.bats`           -> bootc-build/setup-runner/action.yml
* `test_push_image.bats`             -> bootc-build/push-image/action.yml
* `test_scan_image.bats`             -> bootc-build/scan-image/action.yml

Nothing compared them, so an edit to the action alone would leave the suite
testing logic the action no longer runs (what happened to create-release in
#749; see tests/test_create_release_bats_sync.py). This compares each heredoc
with the parsed step. Fix a failure by re-copying the step's `run:` block into
the heredoc, then updating the bats tests for any behaviour that changed.

PODMAN_SOURCE_LOGIC in test_setup_runner.bats is not compared: it reads
${MOCK_OS_RELEASE:-/usr/lib/os-release} instead of /usr/lib/os-release on
purpose, and a grep test in that file checks it instead.
"""
from pathlib import Path
import re

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
BATS_DIR = REPO_ROOT / "tests" / "bats"

# (bats file, heredoc variable, action file, step name)
COPIES = [
    ("test_preflight.bats", "NORMALIZE_SNIPPET", "bootc-build/preflight/action.yml", "Normalize image reference"),
    ("test_preflight.bats", "AUTH_SNIPPET", "bootc-build/preflight/action.yml", "Validate registry auth"),
    ("test_preflight.bats", "SECRETS_SNIPPET", "bootc-build/preflight/action.yml", "Validate required secrets"),
    ("test_validate_pr_title.bats", "VALIDATE_SNIPPET", ".github/actions/validate-pr-title/action.yml", "Validate PR title"),
    ("test_discord_release_notify.bats", "SNIPPET", ".github/actions/discord-release-notify/action.yml", "Post release card to Discord"),
    ("test_setup_runner.bats", "VALIDATION_LOGIC", "bootc-build/setup-runner/action.yml", "Validate native overlay inputs"),
    ("test_setup_runner.bats", "NATIVE_OVERLAY_LOGIC", "bootc-build/setup-runner/action.yml", "Configure native rootful overlay storage"),
    ("test_push_image.bats", "PUSH_LOGIC", "bootc-build/push-image/action.yml", "Push image with retry and skopeo copy for aliases"),
    ("test_scan_image.bats", "SUMMARIZE_LOGIC", "bootc-build/scan-image/action.yml", "Summarize CVE findings"),
]

# Heredocs that are deliberately not verbatim: (bats file, heredoc variable).
NOT_VERBATIM = {("test_setup_runner.bats", "PODMAN_SOURCE_LOGIC")}


def _action_run(action_path, name):
    action = yaml.safe_load((REPO_ROOT / action_path).read_text(encoding="utf-8"))
    matches = [
        step["run"]
        for step in action["runs"]["steps"]
        if step.get("name") == name and "run" in step
    ]
    assert len(matches) == 1, (
        f"expected exactly one step named {name!r} with a run: block in "
        f"{action_path}, found {len(matches)}. If the step was renamed, "
        "update COPIES here and the bats file."
    )
    return matches[0].rstrip("\n")


def _bats_copy(bats_name, var):
    text = (BATS_DIR / bats_name).read_text(encoding="utf-8")
    match = re.search(
        rf"^{var}=\$\(cat <<'(\w+)'\n(.*?)\n\1\n\)$", text, re.S | re.M
    )
    assert match, f"{bats_name} no longer defines {var} as a quoted heredoc"
    return match.group(2)


@pytest.mark.parametrize("bats_name", sorted({c[0] for c in COPIES}))
def test_every_heredoc_is_checked(bats_name):
    text = (BATS_DIR / bats_name).read_text(encoding="utf-8")
    defined = set(re.findall(r"^(\w+)=\$\(cat <<'", text, re.M))
    listed = {var for name, var, _, _ in COPIES if name == bats_name}
    skipped = {var for name, var in NOT_VERBATIM if name == bats_name}
    assert defined == listed | skipped, (
        f"{bats_name} heredocs and COPIES disagree; add new copies to COPIES"
    )


@pytest.mark.parametrize(
    "bats_name,var,action_path,name", COPIES, ids=[f"{c[0]}:{c[1]}" for c in COPIES]
)
def test_bats_copy_matches_action_step(bats_name, var, action_path, name):
    assert _bats_copy(bats_name, var) == _action_run(action_path, name), (
        f"{var} in tests/bats/{bats_name} has drifted from the {name!r} step "
        f"in {action_path}. The bats suite is testing logic the action no "
        "longer runs. Re-copy the step's run: block into the heredoc and "
        "cover any changed behaviour."
    )
