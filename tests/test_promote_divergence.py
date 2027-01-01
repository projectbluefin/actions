import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/reusable-promote-squash.yml"


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def test_divergence_stops_promotion_and_disarms_existing_pr(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "testing")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    (repo / "file").write_text("base\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    git(repo, "branch", "main")
    (repo / "source").write_text("source\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "source change")
    source = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    (repo / "target").write_text("target\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "target-only change")
    target = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/testing", source)
    git(repo, "update-ref", "refs/remotes/origin/main", target)

    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["promote"]["steps"]
    compare = next(s for s in steps if s.get("id") == "compare")
    stop = next(s for s in steps if s.get("name") == "Stop unsafe promotion")
    rebuild = next(s for s in steps if s.get("id") == "rebuild")
    assert "sync_needed == 'true'" in rebuild["if"]
    assert "needs.promote.outputs.sync_needed == 'true'" in workflow["jobs"]["gate"]["if"]
    assert "needs.gate.result == 'success'" in workflow["jobs"]["enqueue"]["if"]

    output = tmp_path / "output"
    output.touch()
    calls = tmp_path / "calls"
    comments = tmp_path / "comments"
    pull_requests = tmp_path / "pull-requests.json"
    fork = {"number": 999, "isCrossRepository": True}
    pull_requests.write_text(json.dumps([fork, {"number": 42, "isCrossRepository": False}]))
    marker = f"<!-- promotion-divergence {source} {target} -->"
    # An outsider posting the marker first must not suppress the warning comment.
    comments.write_text(json.dumps([{"user": {"login": "outsider"}, "body": marker}]))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text('''#!/bin/bash
printf '%s\\n' "$*" >> "$CALLS"
case "$1 $2" in
  "pr list")
    jq --arg fields "${@: -3:1}" 'map(with_entries(select(.key as $key | $fields | split(",") | index($key))))' "$PULL_REQUESTS" |
      jq -r "${@: -1}"
    ;;
  "pr view") printf 'PR_node_%s\\ttrue\\n' "$3" ;;
  "api graphql") if [[ "$*" == *'query('* ]]; then echo queue; fi ;;
  "api --paginate") jq -r "${@: -1}" "$COMMENTS" ;;
  "pr comment") jq --arg body "${@: -1}" '. + [{user: {login: "github-actions[bot]"}, body: $body}]' "$COMMENTS" > "$COMMENTS.new" && mv "$COMMENTS.new" "$COMMENTS" ;;
esac
''')
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "GITHUB_OUTPUT": str(output),
           "SOURCE_BRANCH": "testing", "TARGET_BRANCH": "main", "PROMOTION_BRANCH": "auto/promote-testing-to-main",
           "SOURCE_SHA": source, "TARGET_SHA": target, "REPO": "example/repo", "CALLS": str(calls), "COMMENTS": str(comments),
           "RUNNER_TEMP": str(tmp_path), "PULL_REQUESTS": str(pull_requests)}
    result = subprocess.run(["bash", "-c", compare["run"]], cwd=repo, env=env, capture_output=True, text=True, check=True)
    assert "target_ahead=true" in output.read_text()
    assert "sync_needed=false" in output.read_text()
    result = subprocess.run(["bash", "-c", stop["run"]], cwd=repo, env=env, capture_output=True, text=True, check=True)
    assert "::warning::" in result.stdout and "target-only change" in result.stdout
    stop_calls = calls.read_text()
    assert "pr merge 42 --repo example/repo --disable-auto" in stop_calls
    assert "pr comment 42 --repo example/repo" in stop_calls
    assert any("dequeuePullRequest" in call and "id=PR_node_42" in call for call in stop_calls.splitlines())
    assert "pr view 999 " not in stop_calls
    assert "target-only change" in comments.read_text()
    assert calls.read_text().count("pr comment") == 1
    subprocess.run(["bash", "-c", stop["run"]], cwd=repo, env=env, capture_output=True, text=True, check=True)
    assert calls.read_text().count("pr comment") == 1

    pull_requests.write_text(json.dumps([fork]))
    calls.write_text("")
    subprocess.run(["bash", "-c", stop["run"]], cwd=repo, env=env, capture_output=True, text=True, check=True)
    assert [call.split()[:2] for call in calls.read_text().splitlines()] == [["pr", "list"]]

    git(repo, "update-ref", "refs/remotes/origin/main", git(repo, "rev-parse", f"{source}^"))
    output.write_text("")
    subprocess.run(["bash", "-c", compare["run"]], cwd=repo, env=env, capture_output=True, text=True, check=True)
    assert "target_ahead=false" in output.read_text()
    assert "sync_needed=true" in output.read_text()


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "testing")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "core.hooksPath", str(tmp_path / "no-hooks"))
    (repo / "file").write_text("base\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    git(repo, "branch", "main")
    return repo


def _commit(repo, branch, name, text, message):
    git(repo, "checkout", "-q", branch)
    (repo / name).write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD")


def _squash_promote(repo, source):
    """What the squash promotion leaves on the target: one commit, the source's tree."""
    parent = git(repo, "rev-parse", "main")
    squash = git(repo, "commit-tree", f"{source}^{{tree}}", "-p", parent, "-m", "chore: promote testing to main")
    git(repo, "update-ref", "refs/heads/main", squash)
    return squash


def _compare(tmp_path, repo, source, target):
    git(repo, "update-ref", "refs/remotes/origin/testing", source)
    git(repo, "update-ref", "refs/remotes/origin/main", target)
    workflow = yaml.safe_load(WORKFLOW.read_text())
    compare = next(s for s in workflow["jobs"]["promote"]["steps"] if s.get("id") == "compare")
    output = tmp_path / "output"
    output.write_text("")
    env = {**os.environ, "GITHUB_OUTPUT": str(output), "RUNNER_TEMP": str(tmp_path),
           "SOURCE_BRANCH": "testing", "TARGET_BRANCH": "main"}
    subprocess.run(["bash", "-c", compare["run"]], cwd=repo, env=env, capture_output=True, text=True, check=True)
    listed = tmp_path / "promotion-target-only.txt"
    return output.read_text(), listed.read_text() if listed.exists() else ""


def test_squash_promotions_on_the_target_are_not_divergence(tmp_path):
    # finpilot's model (#791 review): stable keeps every squash commit and is
    # never merged back into main, so the target is never an ancestor of the
    # source. A squash commit carries a tree the source had, so it reverts
    # nothing; promotion must continue.
    repo = _repo(tmp_path)
    first = _commit(repo, "testing", "a", "a\n", "source change a")
    _squash_promote(repo, first)
    second = _commit(repo, "testing", "b", "b\n", "source change b")
    out, listed = _compare(tmp_path, repo, second, git(repo, "rev-parse", "main"))
    assert "target_ahead=false" in out
    assert "sync_needed=true" in out
    assert listed == ""


def test_a_direct_target_commit_after_a_squash_is_divergence(tmp_path):
    repo = _repo(tmp_path)
    first = _commit(repo, "testing", "a", "a\n", "source change a")
    _squash_promote(repo, first)
    hotfix = _commit(repo, "main", "hotfix", "fix\n", "hotfix straight to main")
    second = _commit(repo, "testing", "b", "b\n", "source change b")
    out, listed = _compare(tmp_path, repo, second, hotfix)
    assert "target_ahead=true" in out
    assert "sync_needed=false" in out
    # Only the commit the promotion would revert, not the squash before it.
    assert "hotfix straight to main" in listed
    assert "chore: promote" not in listed


def test_a_target_fix_the_source_already_has_is_not_divergence(tmp_path):
    repo = _repo(tmp_path)
    first = _commit(repo, "testing", "a", "a\n", "source change a")
    _squash_promote(repo, first)
    hotfix = _commit(repo, "main", "hotfix", "fix\n", "hotfix straight to main")
    git(repo, "checkout", "-q", "testing")
    git(repo, "cherry-pick", hotfix)
    second = git(repo, "rev-parse", "HEAD")
    out, listed = _compare(tmp_path, repo, second, hotfix)
    assert "target_ahead=false" in out
    assert listed == ""


def test_target_fixes_ported_in_one_source_squash(tmp_path):
    repo = _repo(tmp_path)
    first = _commit(repo, "testing", "a", "a\n", "source change a")
    _squash_promote(repo, first)
    _commit(repo, "main", "fix-a", "fix a\n", "first target fix")
    target = _commit(repo, "main", "fix-b", "fix b\n", "second target fix")
    source = _commit(repo, "testing", "b", "b\n", "source change b")

    git(repo, "cherry-pick", "--no-commit", f"{target}~2..{target}")
    git(repo, "commit", "-qm", "port both target fixes")
    ported = git(repo, "rev-parse", "HEAD")
    out, listed = _compare(tmp_path, repo, ported, target)
    assert "target_ahead=false" in out
    assert "sync_needed=true" in out
    assert listed == ""

    git(repo, "reset", "--hard", source)
    git(repo, "cherry-pick", f"{target}^")
    partial = git(repo, "rev-parse", "HEAD")
    out, listed = _compare(tmp_path, repo, partial, target)
    assert "target_ahead=true" in out
    assert "sync_needed=false" in out
    assert "second target fix" in listed


def test_a_ported_target_fix_may_be_updated_on_the_source(tmp_path):
    repo = _repo(tmp_path)
    first = _commit(repo, "testing", "pin", "v1\n", "pin v1")
    _squash_promote(repo, first)
    hotfix = _commit(repo, "main", "pin", "v2\n", "hotfix: pin v2")
    _commit(repo, "testing", "b", "b\n", "source change b")
    git(repo, "cherry-pick", hotfix)
    source = _commit(repo, "testing", "pin", "v3\n", "pin v3")
    out, listed = _compare(tmp_path, repo, source, hotfix)
    assert "target_ahead=false" in out
    assert "sync_needed=true" in out
    assert listed == ""


def test_a_rollback_on_the_target_is_divergence(tmp_path):
    # A revert of a promotion on the target restores a tree the source once
    # had; the next promotion must not put the reverted change back.
    repo = _repo(tmp_path)
    first = _commit(repo, "testing", "a", "a\n", "source change a")
    _squash_promote(repo, first)
    bad = _commit(repo, "testing", "b", "b\n", "bad source change")
    _squash_promote(repo, bad)
    git(repo, "checkout", "-q", "main")
    git(repo, "revert", "--no-edit", "HEAD")
    rollback = git(repo, "rev-parse", "HEAD")
    second = _commit(repo, "testing", "c", "c\n", "source change c")
    out, listed = _compare(tmp_path, repo, second, rollback)
    assert "target_ahead=true" in out
    assert "Revert" in listed


def test_a_rollback_matching_an_old_source_revert_is_divergence(tmp_path):
    repo = _repo(tmp_path)
    first = _commit(repo, "testing", "pin", "v1\n", "pin v1")
    _squash_promote(repo, first)
    _commit(repo, "testing", "pin", "v2\n", "pin v2")
    _commit(repo, "testing", "pin", "v1\n", "revert to v1")
    relanded = _commit(repo, "testing", "pin", "v2\n", "pin v2 again")
    _squash_promote(repo, relanded)
    rollback = _commit(repo, "main", "pin", "v1\n", "roll back to v1")
    source = _commit(repo, "testing", "b", "b\n", "source change b")
    out, listed = _compare(tmp_path, repo, source, rollback)
    assert "target_ahead=true" in out
    assert "sync_needed=false" in out
    assert "roll back to v1" in listed


@pytest.mark.parametrize("multi_commit", [False, True])
def test_a_source_revert_of_the_last_promotion_is_not_divergence(tmp_path, multi_commit):
    repo = _repo(tmp_path)
    first = _commit(repo, "testing", "pin", "v1\n", "pin v1")
    _squash_promote(repo, first)
    bad = _commit(repo, "testing", "pin", "v2\n", "pin v2")
    if multi_commit:
        bad = _commit(repo, "testing", "pin", "v3\n", "pin v3")
    target = _squash_promote(repo, bad)
    _commit(repo, "testing", "pin", "v1\n", "restore pin v1")
    source = _commit(repo, "testing", "b", "b\n", "source change b")
    out, listed = _compare(tmp_path, repo, source, target)
    assert "target_ahead=false" in out
    assert "sync_needed=true" in out
    assert listed == ""


def test_restoring_a_reverted_change_on_the_target_is_divergence(tmp_path):
    repo = _repo(tmp_path)
    first = _commit(repo, "testing", "pin", "v1\n", "pin v1")
    _squash_promote(repo, first)
    bad = _commit(repo, "testing", "pin", "v2\n", "pin v2")
    _squash_promote(repo, bad)
    reverted = _commit(repo, "testing", "pin", "v1\n", "revert to v1")
    _squash_promote(repo, reverted)
    restore = _commit(repo, "main", "pin", "v2\n", "restore pin v2")
    source = _commit(repo, "testing", "b", "b\n", "source change b")
    out, listed = _compare(tmp_path, repo, source, restore)
    assert "target_ahead=true" in out
    assert "restore pin v2" in listed
