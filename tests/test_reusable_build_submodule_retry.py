"""Guard and executed tests for submodule checkout retries in reusable-build.yml.

Issue #861: actions/checkout with ``submodules: recursive`` gives up quickly
when an external submodule host (such as codeberg.org) has a transient 5xx
outage, failing the entire image build job before any image work begins.

The build_container job must instead:
  - check out the caller repository with ``submodules: false``,
  - immediately follow with a retry step that skips repositories with no
    submodules and retries shallow recursive submodule updates (with
    ``--force`` so interrupted worktrees are refilled) up to 5 times with
    growing waits, and
  - fail closed when all attempts are exhausted.

The execution tests extract the verbatim ``run:`` block from the workflow YAML
so edits to the workflow cannot silently drift from the test suite.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "reusable-build.yml"

CHECKOUT_STEP = "Checkout"
RETRY_STEP = "Checkout submodules with retry"
SETUP_RUNNER_STEP = "Setup runner"


def _workflow():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _build_steps():
    return _workflow()["jobs"]["build_container"]["steps"]


def _step(steps, name):
    return next(s for s in steps if s.get("name") == name)


def _git(cwd: Path, *args: str) -> str:
    env = dict(
        os.environ,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_AUTHOR_NAME="Test",
        GIT_AUTHOR_EMAIL="test@example.com",
        GIT_COMMITTER_NAME="Test",
        GIT_COMMITTER_EMAIL="test@example.com",
    )
    proc = subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "protocol.file.allow=always", *args],
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def _make_git_repo(path: Path, filename: str, content: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    (path / filename).write_text(content, encoding="utf-8")
    _git(path, "add", filename)
    _git(path, "commit", "-q", "-m", f"add {filename}")


# ── Structural guards ────────────────────────────────────────────────────────


def test_checkout_disables_submodules_and_retry_step_follows():
    steps = _build_steps()
    names = [s.get("name") for s in steps]

    checkout = _step(steps, CHECKOUT_STEP)
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout.get("with", {}).get("submodules") is False, (
        "build_container Checkout must set 'submodules: false' so submodule "
        "fetches run through the retry step instead of actions/checkout"
    )

    assert RETRY_STEP in names, f"missing {RETRY_STEP!r} step in build_container"
    assert names.index(RETRY_STEP) == names.index(CHECKOUT_STEP) + 1
    assert names.index(RETRY_STEP) < names.index(SETUP_RUNNER_STEP)

    retry = _step(steps, RETRY_STEP)
    assert retry.get("shell") == "bash"
    assert "continue-on-error" not in retry
    assert "git" in retry["run"]
    assert "--recursive" in retry["run"]


def test_no_checkout_step_in_reusable_build_enables_submodules():
    wf = _workflow()
    for job_name, job in wf["jobs"].items():
        for step in job.get("steps", []):
            uses = step.get("uses", "")
            if uses.startswith("actions/checkout@"):
                submodules = step.get("with", {}).get("submodules")
                assert submodules in (None, False, "false"), (
                    f"job {job_name!r} step {step.get('name')!r} sets "
                    f"submodules={submodules!r}; use submodules: false with a retry step"
                )


def test_workflow_inputs_and_outputs_unchanged():
    wf = _workflow()
    wc = wf[True]["workflow_call"] if True in wf else wf["on"]["workflow_call"]
    assert set(wc["inputs"].keys()) == {
        "image_flavors",
        "brand_name",
        "stream_name",
        "kernel_pin",
        "architecture",
        "pr_number",
        "scan-severity-threshold",
        "scan-ignore-file",
        "publish_stream_tag",
        "max_layers",
        "rechunk",
    }
    assert set(wc["outputs"].keys()) == {"digests"}


# ── Executed shell tests ─────────────────────────────────────────────────────


def _retry_script() -> str:
    return _step(_build_steps(), RETRY_STEP)["run"]


def _make_stub_env(tmp_path: Path, fail_update_count: int):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git_log = tmp_path / "git.log"
    sleep_log = tmp_path / "sleep.log"
    counter_file = tmp_path / "update_attempts"

    fake_git = bin_dir / "git"
    fake_git.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{git_log}"\n'
        'if [[ " $* " == *" submodule update "* ]]; then\n'
        f'  n=$(cat "{counter_file}" 2>/dev/null || echo 0)\n'
        "  n=$((n + 1))\n"
        f'  printf "%s" "$n" > "{counter_file}"\n'
        f"  if (( n <= {fail_update_count} )); then\n"
        '    echo "fatal: unable to access https://codeberg.org/example.git: 504" >&2\n'
        "    exit 128\n"
        "  fi\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_git.chmod(0o755)

    fake_sleep = bin_dir / "sleep"
    fake_sleep.write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{sleep_log}"\n'
        "exit 0\n",
        encoding="utf-8",
    )
    fake_sleep.chmod(0o755)

    env = dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}")
    return env, git_log, sleep_log


def test_noop_when_no_gitmodules(tmp_path):
    work = tmp_path / "no-submodules"
    work.mkdir()
    env, git_log, sleep_log = _make_stub_env(tmp_path, fail_update_count=99)

    proc = subprocess.run(
        ["bash", "-c", _retry_script()],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert not git_log.exists(), "git should not be called when .gitmodules is absent"
    assert not sleep_log.exists()


def test_noop_when_gitmodules_is_empty(tmp_path):
    work = tmp_path / "empty-gitmodules"
    work.mkdir()
    (work / ".gitmodules").write_text("", encoding="utf-8")
    env, git_log, sleep_log = _make_stub_env(tmp_path, fail_update_count=99)

    proc = subprocess.run(
        ["bash", "-c", _retry_script()],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert not git_log.exists(), "git should not be called when .gitmodules is empty"
    assert not sleep_log.exists()


def test_retries_with_growing_backoff_and_succeeds(tmp_path):
    work = tmp_path / "caller"
    work.mkdir()
    (work / ".gitmodules").write_text(
        '[submodule "ext"]\n\tpath = ext\n\turl = https://codeberg.org/example/ext.git\n',
        encoding="utf-8",
    )
    env, git_log, sleep_log = _make_stub_env(tmp_path, fail_update_count=2)

    proc = subprocess.run(
        ["bash", "-c", _retry_script()],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr

    git_calls = git_log.read_text(encoding="utf-8").splitlines()
    update_calls = [c for c in git_calls if "submodule update" in c]
    assert len(update_calls) == 3
    for call in update_calls:
        assert "-c submodule.fetchJobs=1" in call
        assert "-c url.https://github.com/.insteadOf=git@github.com:" in call
        assert "--init" in call
        assert "--recursive" in call
        assert "--force" in call
        assert "--depth=1" in call

    sleeps = sleep_log.read_text(encoding="utf-8").splitlines()
    assert sleeps == ["10", "20"]


def test_exhausted_retries_fail_closed_without_falling_through(tmp_path):
    work = tmp_path / "caller"
    work.mkdir()
    (work / ".gitmodules").write_text(
        '[submodule "ext"]\n\tpath = ext\n\turl = https://codeberg.org/example/ext.git\n',
        encoding="utf-8",
    )
    env, git_log, sleep_log = _make_stub_env(tmp_path, fail_update_count=99)

    script_with_sentinel = _retry_script() + "\necho PAST_LOOP_SENTINEL\n"
    proc = subprocess.run(
        ["bash", "-c", script_with_sentinel],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode != 0
    assert "PAST_LOOP_SENTINEL" not in proc.stdout
    assert "Submodule checkout failed after 5 attempts" in proc.stderr

    git_calls = git_log.read_text(encoding="utf-8").splitlines()
    update_calls = [c for c in git_calls if "submodule update" in c]
    assert len(update_calls) == 5

    sleeps = sleep_log.read_text(encoding="utf-8").splitlines()
    assert sleeps == ["10", "20", "30", "40"]


def test_real_recursive_submodules_and_interrupted_worktree_recovery(tmp_path):
    """Exercise the real git commands against local nested submodules."""
    nested_src = tmp_path / "nested-src"
    _make_git_repo(nested_src, "nested.txt", "nested-content\n")

    sub_src = tmp_path / "sub-src"
    _make_git_repo(sub_src, "sub.txt", "sub-v1\n")
    (sub_src / "sub.txt").write_text("sub-content\n", encoding="utf-8")
    _git(sub_src, "commit", "-q", "-am", "update sub.txt")
    _git(sub_src, "submodule", "add", nested_src.as_uri(), "nested")
    _git(sub_src, "commit", "-q", "-m", "add nested submodule")
    assert int(_git(sub_src, "rev-list", "--count", "HEAD")) == 3

    super_src = tmp_path / "super-src"
    _make_git_repo(super_src, "root.txt", "root-content\n")
    _git(super_src, "submodule", "add", sub_src.as_uri(), "ext")
    _git(super_src, "commit", "-q", "-m", "add ext submodule")

    # Clone superproject with submodules disabled (mirrors actions/checkout submodules: false).
    checkout = tmp_path / "checkout"
    _git(tmp_path, "clone", "-q", str(super_src), str(checkout))
    assert not (checkout / "ext" / "sub.txt").exists()

    env = dict(
        os.environ,
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="protocol.file.allow",
        GIT_CONFIG_VALUE_0="always",
    )

    proc = subprocess.run(
        ["bash", "-c", _retry_script()],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert (checkout / "ext" / "sub.txt").read_text(encoding="utf-8") == "sub-content\n"
    assert (
        checkout / "ext" / "nested" / "nested.txt"
    ).read_text(encoding="utf-8") == "nested-content\n"
    assert int(_git(checkout / "ext", "rev-list", "--count", "HEAD")) == 1, (
        "submodule update should keep shallow --depth=1 parity with actions/checkout"
    )

    # Simulate an interrupted clone: HEAD matches the pin, but index and files are gone.
    ext_git_dir = Path(_git(checkout / "ext", "rev-parse", "--git-dir"))
    if not ext_git_dir.is_absolute():
        ext_git_dir = (checkout / "ext" / ext_git_dir).resolve()
    (ext_git_dir / "index").unlink()
    (checkout / "ext" / "sub.txt").unlink()
    assert not (ext_git_dir / "index").exists()
    assert not (checkout / "ext" / "sub.txt").exists()

    proc2 = subprocess.run(
        ["bash", "-c", _retry_script()],
        cwd=checkout,
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc2.returncode == 0, proc2.stderr
    assert (ext_git_dir / "index").exists()
    assert (checkout / "ext" / "sub.txt").read_text(encoding="utf-8") == "sub-content\n"
