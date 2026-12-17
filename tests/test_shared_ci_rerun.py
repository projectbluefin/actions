"""Executed coverage for the shared-CI rerun workflow.

``.github/workflows/reusable-shared-ci-rerun.yml`` runs hourly in consumer
repositories and re-runs the failed check on pull requests whose CI broke during
a ``[shared-ci]`` incident. Nothing in this repository executes its inline shell
(the job needs Actions write in the caller), so these tests extract the script
and run it against a stand-in ``gh`` on ``PATH``.

Covered contract:

* an incident whose check has not passed on the default branch yet is skipped,
* an incident that ended re-runs the failed jobs of a PR failed after it opened,
  and leaves the ``<!-- hive-shared-ci-rerun-<n> -->`` marker comment,
* the check name comes from the tracker's ``- Check:`` bullet, with a trailing
  note dropped, and from ``## Affected checks`` for older incidents,
* a PR already carrying that marker is skipped,
* a PR whose check failed before the incident, or passed, is skipped,
* recovery is bounded by the first pass of the default branch's trailing green
  streak, across tip changes, so later passes do not widen it,
* real-sized commit and check-run lists (past the 128 KiB argv limit) are read,
* a ``[shared-ci]`` issue by another author is ignored,
* a refused rerun warns and the next PR is still processed,
* an unresolvable default branch fails the job, and a failed read of the
  default branch's commits or check runs skips the incident instead of
  proving it over from partial data,
* a failed read of a PR's comments or check runs, or a check run with no
  Actions run in ``details_url``, skips that PR without a rerun or marker.

The extraction helper pins the job and step the tests depend on, so a rename
fails loudly here instead of silently dropping coverage.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "reusable-shared-ci-rerun.yml"
REPO = "projectbluefin/example"

FAKE_GH = '''#!/usr/bin/env python3
import json
import os
import pathlib
import sys

root = pathlib.Path(os.environ["FAKE_GH_ROOT"])
args = sys.argv[1:]
with (root / "calls.jsonl").open("a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\\n")
fixtures = json.loads((root / "fixtures.json").read_text(encoding="utf-8"))


def emit(obj):
    print(json.dumps(obj))
    raise SystemExit(0)


def fail(message):
    print(message, file=sys.stderr)
    raise SystemExit(1)


def api_url():
    for arg in args:
        if arg.startswith("repos/"):
            return arg
    fail(f"fake gh: no repos/ URL in {args!r}")


if args[0] == "api":
    url = api_url()
    path = url.split("?", 1)[0]
    # Each fail_api entry is a path suffix, optionally followed by argument
    # prefixes that must also be present ("repos/x/commits since=").
    for entry in fixtures.get("fail_api", []):
        suffix, *needed = entry.split()
        if path.endswith(suffix) and all(
            any(arg.startswith(prefix) for arg in args) for prefix in needed
        ):
            fail(f"HTTP 502: fake outage for {url}")
    if "/commits/" in url and url.endswith("/check-runs"):
        ref = url.split("/commits/", 1)[1].rsplit("/check-runs", 1)[0]
        emit({"check_runs": fixtures["check_runs"].get(ref, [])})
    if url.endswith("/commits"):
        if any(arg.startswith("until=") for arg in args):
            emit(fixtures.get("base_commit", []))
        emit(fixtures.get("commits") or [{"sha": fixtures["default_branch"]}])
    if "/issues/" in url and "/comments" in url:
        number = url.split("/issues/", 1)[1].split("?", 1)[0].split("/", 1)[0]
        emit(fixtures.get("comments", {}).get(number, []))
    if "/issues" in url:
        emit(fixtures.get("issues", []))
    emit({"default_branch": fixtures["default_branch"]})

if args[0] == "pr" and args[1] == "list":
    emit(fixtures.get("pulls", []))

if args[0] == "run" and args[1] == "rerun":
    run_id = args[2]
    if run_id in fixtures.get("refuse_rerun_ids", []):
        fail(f"HTTP 403: cannot rerun run {run_id}")
    with (root / "reruns.jsonl").open("a", encoding="utf-8") as log:
        log.write(run_id + "\\n")
    raise SystemExit(0)

if args[0] == "pr" and args[1] == "comment":
    body = args[args.index("--body") + 1]
    with (root / "comments.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({"pr": args[2], "body": body}) + "\\n")
    raise SystemExit(0)

fail(f"fake gh: unhandled arguments {args!r}")
'''

INCIDENT_NUMBER = 1470
INCIDENT_CREATED = "2026-12-11T10:00:00Z"
CHECK = "Canary"


def workflow() -> dict:
    assert WORKFLOW_PATH.is_file(), f"Workflow not found: {WORKFLOW_PATH}"
    return yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))


def job() -> dict:
    jobs = workflow()["jobs"]
    assert list(jobs) == ["rerun"], "expected one job named rerun"
    return jobs["rerun"]


def job_script() -> str:
    steps = [step for step in job()["steps"] if "gh run rerun" in step.get("run", "")]
    assert len(steps) == 1, "expected exactly one step that runs `gh run rerun`"
    return steps[0]["run"]


def incident(
    *,
    number: int = INCIDENT_NUMBER,
    author: str = "hivecommons-hive[bot]",
    created: str = INCIDENT_CREATED,
    body: str | None = None,
) -> dict:
    if body is None:
        body = (
            "<!-- hive-shared-ci-tracker -->\n"
            "**Summary:** Rekor is down.\n\n"
            "### Evidence\n\n"
            f"- Check: `{CHECK}`\n"
            "- Default branch: red on `main` since 10:00 UTC\n\n"
            "### Next step\n\nRe-run after the service recovers.\n"
        )
    return {
        "number": number,
        "title": f"[shared-ci] {CHECK} failing on every PR",
        "body": body,
        "created_at": created,
        "user": {"login": author},
    }


def check_run(
    *,
    started: str,
    completed: str | None,
    conclusion: str | None,
    run_id: int,
) -> dict:
    return {
        "status": "completed" if completed else "in_progress",
        "conclusion": conclusion,
        "started_at": started,
        "completed_at": completed,
        "details_url": (
            f"https://github.com/{REPO}/actions/runs/{run_id}/job/9"
            if run_id is not None
            else ""
        ),
    }


class Run:
    def __init__(self, tmp_path: Path, proc: subprocess.CompletedProcess):
        self.tmp_path = tmp_path
        self.proc = proc

    @property
    def output(self) -> str:
        return self.proc.stdout + self.proc.stderr

    def _lines(self, name: str) -> list[str]:
        path = self.tmp_path / "fake" / name
        if not path.exists():
            return []
        return [line for line in path.read_text(encoding="utf-8").splitlines() if line]

    @property
    def reruns(self) -> list[str]:
        return self._lines("reruns.jsonl")

    @property
    def comments(self) -> list[dict]:
        return [json.loads(line) for line in self._lines("comments.jsonl")]


def run_workflow(
    tmp_path: Path,
    *,
    issues: list[dict] | None = None,
    pulls: list[dict] | None = None,
    check_runs: dict[str, list[dict]] | None = None,
    comments: dict[str, list[dict]] | None = None,
    refuse_rerun_ids: list[str] | None = None,
    default_branch: str = "main",
    commits: list[str] | None = None,
    base_commit: str | None = None,
    commit_message: str = "",
    fail_api: list[str] | None = None,
) -> Run:
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "fixtures.json").write_text(
        json.dumps(
            {
                "default_branch": default_branch,
                "issues": issues if issues is not None else [incident()],
                "pulls": pulls or [],
                "check_runs": check_runs or {},
                "comments": comments or {},
                "refuse_rerun_ids": refuse_rerun_ids or [],
                "commits": [
                    {"sha": sha, "commit": {"message": commit_message}}
                    for sha in commits or []
                ],
                "base_commit": [{"sha": base_commit}] if base_commit else [],
                "fail_api": fail_api or [],
            }
        ),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(FAKE_GH, encoding="utf-8")
    gh.chmod(0o755)

    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_GH_ROOT": str(fake),
        "REPO": REPO,
        "GH_TOKEN": "fake-token",
    }
    proc = subprocess.run(
        ["bash", "--noprofile", "--norc", "-c", job_script()],
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    return Run(tmp_path, proc)


def test_workflow_grants_only_the_permissions_the_job_needs():
    assert job()["permissions"] == {
        "actions": "write",
        "checks": "read",
        "issues": "read",
        "pull-requests": "write",
        "contents": "read",
    }
    assert workflow()[True] == {"workflow_call": None}


def test_workflow_checks_out_no_pull_request():
    uses = [step.get("uses", "") for step in job()["steps"]]
    assert not [use for use in uses if use.startswith("actions/checkout")]


def test_incident_not_over_is_skipped(tmp_path: Path):
    result = run_workflow(
        tmp_path,
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            # The check last passed before the incident opened, so the outage
            # may still be ongoing.
            "main": [
                check_run(
                    started="2026-12-11T08:00:00Z",
                    completed="2026-12-11T08:10:00Z",
                    conclusion="success",
                    run_id=100,
                )
            ],
            "head-12": [
                check_run(
                    started="2026-12-11T10:05:00Z",
                    completed="2026-12-11T10:15:00Z",
                    conclusion="failure",
                    run_id=200,
                )
            ],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert "not over" in result.output
    assert result.reruns == []
    assert result.comments == []


def test_ended_incident_reruns_the_failed_pr_check_and_marks_it(tmp_path: Path):
    result = run_workflow(
        tmp_path,
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            "main": [
                check_run(
                    started="2026-12-11T12:00:00Z",
                    completed="2026-12-11T12:10:00Z",
                    conclusion="success",
                    run_id=100,
                )
            ],
            "head-12": [
                check_run(
                    started="2026-12-11T10:05:00Z",
                    completed="2026-12-11T10:15:00Z",
                    conclusion="failure",
                    run_id=200,
                )
            ],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert result.reruns == ["200"]
    assert len(result.comments) == 1
    comment = result.comments[0]
    assert comment["pr"] == "12"
    assert comment["body"].startswith(f"<!-- hive-shared-ci-rerun-{INCIDENT_NUMBER} -->")
    assert (
        "Re-ran the failed `Canary` jobs after shared-CI incident #1470 ended"
        in comment["body"]
    )
    assert "`Canary` passed on main at 2026-12-11T12:10:00Z" in comment["body"]


def test_pr_with_the_marker_is_skipped(tmp_path: Path):
    result = run_workflow(
        tmp_path,
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        comments={
            "12": [{"body": f"<!-- hive-shared-ci-rerun-{INCIDENT_NUMBER} -->"}]
        },
        check_runs={
            "main": [
                check_run(
                    started="2026-12-11T12:00:00Z",
                    completed="2026-12-11T12:10:00Z",
                    conclusion="success",
                    run_id=100,
                )
            ],
            "head-12": [
                check_run(
                    started="2026-12-11T10:05:00Z",
                    completed="2026-12-11T10:15:00Z",
                    conclusion="failure",
                    run_id=200,
                )
            ],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert result.reruns == []
    assert result.comments == []


@pytest.mark.parametrize(
    "pr_run",
    [
        # Failed before the incident opened: that belongs to an older incident.
        check_run(
            started="2026-12-11T09:00:00Z",
            completed="2026-12-11T09:10:00Z",
            conclusion="failure",
            run_id=200,
        ),
        # Passed after it opened: nothing to re-run.
        check_run(
            started="2026-12-11T10:05:00Z",
            completed="2026-12-11T10:15:00Z",
            conclusion="success",
            run_id=200,
        ),
        # Started after main went green again: an ordinary failure, even though
        # the incident issue is still open.
        check_run(
            started="2026-12-11T12:30:00Z",
            completed="2026-12-11T12:40:00Z",
            conclusion="failure",
            run_id=200,
        ),
    ],
    ids=["failed-before-incident", "passed-after-incident", "failed-after-incident-ended"],
)
def test_pr_checks_that_do_not_need_a_rerun_are_skipped(tmp_path: Path, pr_run: dict):
    result = run_workflow(
        tmp_path,
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            "main": [
                check_run(
                    started="2026-12-11T12:00:00Z",
                    completed="2026-12-11T12:10:00Z",
                    conclusion="success",
                    run_id=100,
                )
            ],
            "head-12": [pr_run],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert result.reruns == []
    assert result.comments == []


def _main_run(started: str, conclusion: str, run_id: int) -> dict:
    hour, minute = started[11:13], started[14:16]
    return check_run(
        started=started,
        completed=f"2026-12-11T{hour}:{int(minute) + 5:02d}:00Z",
        conclusion=conclusion,
        run_id=run_id,
    )


def _pr_failure(started: str) -> dict:
    return check_run(
        started=started,
        completed=started.replace(":00Z", ":30Z"),
        conclusion="failure",
        run_id=200,
    )


@pytest.mark.parametrize(
    ("pr_started", "rerun"),
    [("2026-12-11T12:30:00Z", False), ("2026-12-11T11:00:00Z", True)],
    ids=["failed-between-main-successes", "failed-during-outage"],
)
def test_later_main_successes_do_not_move_the_recovery_bound(
    tmp_path: Path, pr_started: str, rerun: bool
):
    result = run_workflow(
        tmp_path,
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            "main": [
                _main_run("2026-12-11T12:00:00Z", "success", 100),
                _main_run("2026-12-11T13:00:00Z", "success", 101),
            ],
            "head-12": [_pr_failure(pr_started)],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert result.reruns == (["200"] if rerun else [])
    if rerun:
        assert "passed on main at 2026-12-11T12:05:00Z" in result.comments[0]["body"]


def test_recovery_bound_survives_a_new_default_branch_tip(tmp_path: Path):
    # The first recovery ran on an older commit; the tip only has a later pass.
    result = run_workflow(
        tmp_path,
        commits=["tip-2", "tip-1"],
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            "tip-2": [_main_run("2026-12-11T13:00:00Z", "success", 101)],
            "tip-1": [_main_run("2026-12-11T12:00:00Z", "success", 100)],
            "head-12": [_pr_failure("2026-12-11T12:30:00Z")],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert result.reruns == []


def test_recovery_on_the_tip_from_before_the_incident_bounds_it(tmp_path: Path):
    # The red tip was re-run green at 12:00; a newer commit then passed at 13:00.
    result = run_workflow(
        tmp_path,
        commits=["tip-2"],
        base_commit="tip-0",
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            "tip-2": [_main_run("2026-12-11T13:00:00Z", "success", 101)],
            "tip-0": [
                _main_run("2026-12-11T09:00:00Z", "failure", 99),
                _main_run("2026-12-11T12:00:00Z", "success", 100),
            ],
            "head-12": [_pr_failure("2026-12-11T12:30:00Z")],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert result.reruns == []


def test_real_sized_commit_and_run_lists_are_read(tmp_path: Path):
    # Real commits are ~6.5 KB and check runs ~3 KB: 30 of each is far past the
    # 128 KiB limit on one argv string, so jq must read them from stdin.
    tips = [f"tip-{n}" for n in range(30)]
    output = {"title": "Canary", "summary": "ok", "text": "x" * 6000}
    result = run_workflow(
        tmp_path,
        commits=tips,
        commit_message="m" * 6500,
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            **{
                tip: [
                    {
                        **_main_run(f"2026-12-11T12:{n:02d}:00Z", "success", 100 + n),
                        "output": output,
                    }
                ]
                for n, tip in enumerate(tips)
            },
            "head-12": [_pr_failure("2026-12-11T11:00:00Z")],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert result.reruns == ["200"]
    assert "passed on main at 2026-12-11T12:05:00Z" in result.comments[0]["body"]


def test_recovery_bound_starts_after_the_last_main_failure(tmp_path: Path):
    # A pass, then another failure: the outage only ended at the 12:30 pass.
    result = run_workflow(
        tmp_path,
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            "main": [
                _main_run("2026-12-11T11:00:00Z", "success", 100),
                _main_run("2026-12-11T11:30:00Z", "failure", 101),
                _main_run("2026-12-11T12:30:00Z", "success", 102),
            ],
            "head-12": [_pr_failure("2026-12-11T12:00:00Z")],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert result.reruns == ["200"]
    assert "passed on main at 2026-12-11T12:35:00Z" in result.comments[0]["body"]


def test_shared_ci_issue_from_another_author_is_ignored(tmp_path: Path):
    result = run_workflow(
        tmp_path,
        issues=[incident(author="someone-else")],
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            "main": [
                check_run(
                    started="2026-12-11T12:00:00Z",
                    completed="2026-12-11T12:10:00Z",
                    conclusion="success",
                    run_id=100,
                )
            ],
            "head-12": [
                check_run(
                    started="2026-12-11T10:05:00Z",
                    completed="2026-12-11T10:15:00Z",
                    conclusion="failure",
                    run_id=200,
                )
            ],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert result.reruns == []
    assert result.comments == []


@pytest.mark.parametrize(
    ("body", "check"),
    [
        (
            "<!-- hive-shared-ci-tracker -->\n\n### Evidence\n\n"
            "- Check: `Canary`, red on `main` and PRs #1, #2.\n",
            "Canary",
        ),
        (
            "## Evidence\n\nRekor is down.\n\n## Affected checks\n\n- `Canary`\n",
            "Canary",
        ),
        (
            "## Affected checks\n\n"
            "- `pass1 / publish / publish`, `pass1 / publish0 / publish`\n",
            "pass1 / publish / publish",
        ),
    ],
    ids=["tracker-with-note", "affected-checks-section", "several-checks-on-one-bullet"],
)
def test_affected_check_is_read_from_each_incident_body_format(
    tmp_path: Path, body: str, check: str
):
    result = run_workflow(
        tmp_path,
        issues=[incident(body=body)],
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            "main": [
                check_run(
                    started="2026-12-11T12:00:00Z",
                    completed="2026-12-11T12:10:00Z",
                    conclusion="success",
                    run_id=100,
                )
            ],
            "head-12": [
                check_run(
                    started="2026-12-11T10:05:00Z",
                    completed="2026-12-11T10:15:00Z",
                    conclusion="failure",
                    run_id=200,
                )
            ],
        },
    )

    assert result.proc.returncode == 0, result.output
    assert result.reruns == ["200"]
    assert len(result.comments) == 1
    assert f"Re-ran the failed `{check}` jobs" in result.comments[0]["body"]


def test_refused_rerun_warns_and_continues_with_the_next_pr(tmp_path: Path):
    result = run_workflow(
        tmp_path,
        pulls=[
            {"number": 12, "headRefOid": "head-12"},
            {"number": 13, "headRefOid": "head-13"},
        ],
        check_runs={
            "main": [
                check_run(
                    started="2026-12-11T12:00:00Z",
                    completed="2026-12-11T12:10:00Z",
                    conclusion="success",
                    run_id=100,
                )
            ],
            "head-12": [
                check_run(
                    started="2026-12-11T10:05:00Z",
                    completed="2026-12-11T10:15:00Z",
                    conclusion="failure",
                    run_id=200,
                )
            ],
            "head-13": [
                check_run(
                    started="2026-12-11T10:06:00Z",
                    completed="2026-12-11T10:16:00Z",
                    conclusion="failure",
                    run_id=201,
                )
            ],
        },
        refuse_rerun_ids=["200"],
    )

    assert result.proc.returncode == 0, result.output
    assert "refused to re-run run 200" in result.output
    assert result.reruns == ["201"]
    assert [comment["pr"] for comment in result.comments] == ["13"]


def _ended_incident_runs(*prs: int) -> dict[str, list[dict]]:
    runs = {
        "main": [
            check_run(
                started="2026-12-11T12:00:00Z",
                completed="2026-12-11T12:10:00Z",
                conclusion="success",
                run_id=100,
            )
        ]
    }
    for offset, pr in enumerate(prs):
        runs[f"head-{pr}"] = [
            check_run(
                started=f"2026-12-11T10:0{5 + offset}:00Z",
                completed=f"2026-12-11T10:1{5 + offset}:00Z",
                conclusion="failure",
                run_id=200 + offset,
            )
        ]
    return runs


def test_unresolved_default_branch_fails_the_job(tmp_path: Path):
    result = run_workflow(
        tmp_path,
        default_branch="",
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs=_ended_incident_runs(12),
    )

    assert result.proc.returncode == 1, result.output
    assert "Could not resolve the default branch" in result.output
    assert result.reruns == []
    assert result.comments == []


def test_failed_default_branch_commit_list_skips_the_incident(tmp_path: Path):
    # Without the skip, the job would fall back to the tip alone and treat its
    # pass as proof the outage is over.
    result = run_workflow(
        tmp_path,
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs=_ended_incident_runs(12),
        # Only the "since" listing fails; the tip lookup still answers.
        fail_api=[f"repos/{REPO}/commits since="],
    )

    assert result.proc.returncode == 0, result.output
    assert "Could not list main commits" in result.output
    assert f"skipping incident #{INCIDENT_NUMBER}" in result.output
    assert result.reruns == []
    assert result.comments == []


def test_failed_default_branch_check_run_read_skips_the_incident(tmp_path: Path):
    # One commit's runs cannot be read. Its run may be the failure that keeps
    # the incident open, so the pass on the other commit must not prove it over.
    result = run_workflow(
        tmp_path,
        commits=["c-newer", "c-older"],
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs={
            **_ended_incident_runs(12),
            "c-older": [
                check_run(
                    started="2026-12-11T12:00:00Z",
                    completed="2026-12-11T12:10:00Z",
                    conclusion="success",
                    run_id=100,
                )
            ],
        },
        fail_api=["/commits/c-newer/check-runs"],
    )

    assert result.proc.returncode == 0, result.output
    assert f"Could not read check runs for '{CHECK}' on main" in result.output
    assert result.reruns == []
    assert result.comments == []


@pytest.mark.parametrize(
    ("failing", "warning"),
    [
        ("/issues/12/comments", "Could not read comments for PR #12"),
        (
            "/commits/head-12/check-runs",
            f"Could not read '{CHECK}' check runs for PR #12",
        ),
    ],
    ids=["comments", "check-runs"],
)
def test_failed_pr_read_skips_that_pr_and_continues(
    tmp_path: Path, failing: str, warning: str
):
    # An unreadable comment list could hide the marker, so re-running anyway
    # would repeat the rerun and the comment every hour.
    result = run_workflow(
        tmp_path,
        pulls=[
            {"number": 12, "headRefOid": "head-12"},
            {"number": 13, "headRefOid": "head-13"},
        ],
        check_runs=_ended_incident_runs(12, 13),
        fail_api=[failing],
    )

    assert result.proc.returncode == 0, result.output
    assert warning in result.output
    # The read failure must stop at its own guard, not fall through to a
    # later one that happens to skip the PR too.
    assert "has no single Actions run" not in result.output
    assert result.reruns == ["201"]
    assert [comment["pr"] for comment in result.comments] == ["13"]


def test_check_run_without_an_actions_run_is_skipped(tmp_path: Path):
    runs = _ended_incident_runs(12)
    runs["head-12"][0]["details_url"] = "https://ci.example.com/build/42"

    result = run_workflow(
        tmp_path,
        pulls=[{"number": 12, "headRefOid": "head-12"}],
        check_runs=runs,
    )

    assert result.proc.returncode == 0, result.output
    assert "has no single Actions run in details_url" in result.output
    assert result.reruns == []
    assert result.comments == []
