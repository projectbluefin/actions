"""Workflow contract: an App token that files issues must request issues write.

GitHub App tokens get their permissions from the `permission-*` inputs on the
`actions/create-github-app-token` step. A workflow-level `permissions:` block
grants the same-named scopes to `GITHUB_TOKEN` only; it does not widen the App
token. So a token minted with `permission-contents: read` can fetch files but
`gh issue create` fails with 403 the first time a scheduler tries to report.

projectbluefin/actions#835: `factory-drift.yml` was about to become the second
place this bit, after the same class of gap in `factory-health.yml` was fixed.
The check below runs over every workflow in the repo, so a new App token step
cannot reintroduce the gap by copying an older step.

The contract is intentionally narrow: a token is only judged when a step that
references `steps.<id>.outputs.token` also runs `gh issue create`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
APP_TOKEN_ACTION = "actions/create-github-app-token@"

ISSUE_CREATE = "gh issue create"


def _workflow_files() -> list[Path]:
    return sorted(WORKFLOWS.glob("*.yml")) + sorted(WORKFLOWS.glob("*.yaml"))


def _steps(workflow: Path):
    """Yield ``(job_id, step)`` pairs for every step in a workflow file."""
    document = yaml.safe_load(workflow.read_text()) or {}
    for job_id, job in (document.get("jobs") or {}).items():
        if not isinstance(job, dict):
            continue
        for step in job.get("steps") or []:
            if isinstance(step, dict):
                yield job_id, step


def _token_permissions(step: dict) -> dict[str, str] | None:
    """Return the App-token permissions requested by a token step, else None."""
    if not str(step.get("uses", "")).startswith(APP_TOKEN_ACTION):
        return None
    with_ = step.get("with") or {}
    return {
        key.removeprefix("permission-"): str(value).strip()
        for key, value in with_.items()
        if key.startswith("permission-")
    }


def _step_texts(step: dict) -> list[str]:
    """Every string a step interpolates, from env, with, and run."""
    texts = []
    for key in ("env", "with"):
        value = step.get(key) or {}
        if isinstance(value, dict):
            texts.extend(str(item) for item in value.values())
    if isinstance(step.get("run"), str):
        texts.append(step["run"])
    return texts


def _uses_token(step: dict, token_id: str) -> bool:
    token_ref = f"steps.{token_id}.outputs.token"
    return any(token_ref in text for text in _step_texts(step))


def _issue_creating_steps_using(workflow: Path, token_id: str):
    for job_id, step in _steps(workflow):
        if ISSUE_CREATE in str(step.get("run") or "") and _uses_token(step, token_id):
            yield job_id, step


@pytest.mark.parametrize("workflow", _workflow_files(), ids=lambda path: path.name)
def test_app_tokens_used_for_issue_creation_request_issues_write(workflow: Path):
    failures = []

    for job_id, token_step in _steps(workflow):
        permissions = _token_permissions(token_step)
        if permissions is None:
            continue
        token_id = token_step.get("id")
        if not token_id:
            continue

        for consumer_job, consumer_step in _issue_creating_steps_using(workflow, token_id):
            name = consumer_step.get("name", "<unnamed step>")
            if permissions.get("issues") != "write":
                failures.append(
                    f"{workflow.name}:{job_id}: token step {token_id!r} is used by "
                    f"{consumer_job}:{name!r} to run `{ISSUE_CREATE}` but requests "
                    f"permission-issues={permissions.get('issues')!r}; add "
                    "`permission-issues: write` to the token step"
                )

    assert not failures, "\n".join(failures)


def test_contract_covers_the_drift_workflow():
    """Guard the test itself: a renamed step id must not make the check vacuous."""
    workflow = WORKFLOWS / "factory-drift.yml"
    token_ids = {
        step.get("id")
        for _, step in _steps(workflow)
        if _token_permissions(step) is not None
    }
    assert token_ids, "factory-drift.yml no longer has an App token step"

    assert any(
        list(_issue_creating_steps_using(workflow, token_id))
        for token_id in token_ids
    ), (
        "factory-drift.yml files drift issues with its App token; the contract "
        "test must keep detecting that pairing"
    )


REPO_LIST = re.compile(
    r"(?:CONSUMER|IMAGE)_REPOS=\(\s*((?:\s*projectbluefin/\S+\s*)+)\)",
    re.MULTILINE,
)


def _workflow_repos(workflow: Path) -> set[str]:
    """Repos the workflow itself names in its CONSUMER_REPOS/IMAGE_REPOS arrays."""
    text = workflow.read_text()
    repos = set()
    for block in REPO_LIST.findall(text):
        for line in block.splitlines():
            line = line.strip()
            if line.startswith("projectbluefin/"):
                repos.add(line.removeprefix("projectbluefin/"))
    return repos


def test_contract_parses_the_drift_workflow_repos():
    """Guard the extraction: an unparsed repo list must not empty the check."""
    repos = _workflow_repos(WORKFLOWS / "factory-drift.yml")
    assert repos, (
        "factory-drift.yml declares its consumer repos in CONSUMER_REPOS; "
        "_workflow_repos no longer parses them, so the token scope check "
        "returns early instead of comparing"
    )


@pytest.mark.parametrize("workflow", _workflow_files(), ids=lambda path: path.name)
def test_app_token_repositories_stay_inside_the_repos_the_workflow_names(workflow: Path):
    """A token that files issues must not hold write scope beyond its own repos.

    ``owner:`` without ``repositories:`` gives the token every repository the
    App is installed on. When the workflow declares the consumer repos it
    reads, the token list has to match them exactly: a repo missing there
    breaks the fetch at runtime, an extra one widens the write scope.
    """
    repos = _workflow_repos(workflow)
    if not repos:
        return

    failures = []
    for job_id, step in _steps(workflow):
        permissions = _token_permissions(step)
        if permissions is None or "issues" not in permissions:
            continue
        with_ = step.get("with") or {}
        listed = {
            name.strip()
            for name in str(with_.get("repositories", "")).split(",")
            if name.strip()
        }
        if listed != repos:
            failures.append(
                f"{workflow.name}:{job_id}: token step {step.get('id')!r} can write "
                f"issues in {sorted(listed) or 'every installed repo'}; the workflow "
                f"names {sorted(repos)}. Set `repositories: "
                f"{','.join(sorted(repos))}`"
            )

    assert not failures, "\n".join(failures)
