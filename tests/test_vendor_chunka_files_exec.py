"""
vendor-chunka-files.yml holds `contents: write`, reads values out of the pull
request's own diff and commits a downloaded file that later runs as root in
`buildah build`. Its refusals are the only thing between a replaced upstream
asset and that commit, so the steps' shell is executed for real here, with a
stub `curl` on PATH. GitHub runs a step without `shell:` as `bash -e`.

The committed bootc-build/chunka/Containerfile.splitter is also checked
against the reviewed CHUNKAH_SHA256. The upstream file leaves the default
chunkah image unpinned and Renovate adds a digest to that one line, so the
digest is removed before hashing; any other edit fails.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "vendor-chunka-files.yml"
ACTION = REPO_ROOT / "bootc-build" / "chunka" / "action.yml"
SPLITTER = REPO_ROOT / "bootc-build" / "chunka" / "Containerfile.splitter"

EXTRACT = "Extract CHUNKAH_VERSION from action.yml"
DIGEST = "Verify expected CHUNKAH digest is present"
DOWNLOAD = "Download and verify Containerfile.splitter"
COMMIT = "Commit if changed"

PAYLOAD = b"FROM scratch\n"
PAYLOAD_SHA256 = hashlib.sha256(PAYLOAD).hexdigest()

# Records its arguments and writes $STUB_PAYLOAD to the -o path.
CURL_STUB = """#!/bin/bash
printf '%s\\n' "$@" > "$STUB_LOG"
while [ $# -gt 0 ]; do
  if [ "$1" = "-o" ]; then cat "$STUB_PAYLOAD" > "$2"; exit 0; fi
  shift
done
exit 2
"""


@pytest.fixture(scope="module")
def job() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["vendor-containerfile-splitter"]


def _step(job: dict, name: str) -> dict:
    steps = [s for s in job["steps"] if s.get("name") == name]
    assert len(steps) == 1, f"expected exactly one '{name}' step"
    return steps[0]


@pytest.fixture
def run(job, tmp_path):
    """Run one step in a scratch checkout; returns (result, outputs)."""
    (tmp_path / "work" / "bootc-build" / "chunka").mkdir(parents=True)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    curl = bindir / "curl"
    curl.write_text(CURL_STUB)
    curl.chmod(0o755)
    (tmp_path / "payload").write_bytes(PAYLOAD)

    def _run(name: str, action: str | None = None, **env: str):
        if action is not None:
            (tmp_path / "work/bootc-build/chunka/action.yml").write_text(action)
        output = tmp_path / "output"
        output.write_text("")
        result = subprocess.run(
            ["bash", "-e", "-c", _step(job, name)["run"]],
            cwd=tmp_path / "work",
            env={
                "PATH": f"{bindir}:/usr/bin:/bin",
                "HOME": str(tmp_path),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GITHUB_OUTPUT": str(output),
                "STUB_LOG": str(tmp_path / "curl.log"),
                "STUB_PAYLOAD": str(tmp_path / "payload"),
                **env,
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result, output.read_text()

    return _run


def _action(version: str = "v0.6.0", sha: str | None = PAYLOAD_SHA256) -> str:
    text = f'        CHUNKAH_VERSION="{version}"\n'
    if sha is not None:
        text += f'        CHUNKAH_SHA256="{sha}"\n'
    return text


# --- version read from the pull request ---------------------------------------


def test_release_tag_is_passed_on(run):
    result, outputs = run(EXTRACT, _action("v1.22.333"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert outputs == "version=v1.22.333\n"


@pytest.mark.parametrize(
    "version",
    [
        "v1.0.0$(touch pwned)",
        "v1.0.0/../../../evil/repo/releases/download/v1.0.0",
        "xv1.0.0",
        "1.0.0",
        "v1.0",
        "latest",
    ],
)
def test_anything_but_a_release_tag_is_refused(run, version):
    result, outputs = run(EXTRACT, _action(version))
    assert result.returncode != 0
    assert "is not a vX.Y.Z release tag" in result.stdout
    assert outputs == ""


def test_two_versions_are_refused(run):
    result, outputs = run(EXTRACT, _action("v1.0.0") + _action("v2.0.0"))
    assert result.returncode != 0
    assert outputs == ""


# --- reviewed checksum ----------------------------------------------------------


def test_reviewed_checksum_is_read_from_the_real_action(run):
    result, outputs = run(DIGEST, ACTION.read_text(encoding="utf-8"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.fullmatch(r"sha256=[a-f0-9]{64}\n", outputs)


@pytest.mark.parametrize(
    "sha",
    [None, "", "a" * 63, "a" * 65, "g" * 64, "A" * 64],
    ids=["missing", "empty", "short", "long", "not-hex", "uppercase"],
)
def test_missing_or_malformed_checksum_is_refused(run, sha):
    result, outputs = run(DIGEST, _action(sha=sha))
    assert result.returncode != 0
    assert outputs == ""


def test_commented_out_checksum_is_not_accepted(run):
    result, outputs = run(DIGEST, f'        # CHUNKAH_SHA256="{PAYLOAD_SHA256}"\n')
    assert result.returncode != 0
    assert outputs == ""


def test_two_checksums_are_refused(run):
    result, outputs = run(DIGEST, _action() + _action(sha="b" * 64))
    assert result.returncode != 0
    assert outputs == ""


# --- download -------------------------------------------------------------------


def test_matching_download_is_accepted(run, tmp_path):
    result, _ = run(DOWNLOAD, VERSION="v0.6.0", EXPECTED_SHA256=PAYLOAD_SHA256)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (tmp_path / "work/bootc-build/chunka/Containerfile.splitter").read_bytes() == PAYLOAD
    assert (
        "https://github.com/coreos/chunkah/releases/download/v0.6.0/Containerfile.splitter"
        in (tmp_path / "curl.log").read_text().splitlines()
    )


@pytest.mark.parametrize("expected", ["0" * 64, ""], ids=["mismatch", "empty"])
def test_download_that_does_not_match_the_checksum_fails(run, expected):
    result, _ = run(DOWNLOAD, VERSION="v0.6.0", EXPECTED_SHA256=expected)
    assert result.returncode != 0


# --- wiring: a failed check must stop the commit --------------------------------


def test_checks_run_before_the_commit_and_cannot_be_skipped(job):
    names = [s.get("name") for s in job["steps"]]
    order = [names.index(n) for n in (EXTRACT, DIGEST, DOWNLOAD, COMMIT)]
    assert order == sorted(order)
    for name in (EXTRACT, DIGEST, DOWNLOAD, COMMIT):
        step = _step(job, name)
        assert "if" not in step, f"'{name}' must run only after every earlier step passed"
        assert "continue-on-error" not in step
    download_env = _step(job, DOWNLOAD)["env"]
    assert download_env["EXPECTED_SHA256"] == "${{ steps.integrity.outputs.sha256 }}"
    assert download_env["VERSION"] == "${{ steps.version.outputs.version }}"


def test_fork_pull_requests_never_run_the_job(job):
    condition = " ".join(job["if"].split())
    assert condition == (
        "github.event.pull_request.head.repo.full_name == github.repository"
        " && startsWith(github.head_ref, 'renovate/')"
    )


# --- commit ---------------------------------------------------------------------


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        # No host Git config, hooks or GIT_* variables may reach the scratch repos.
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(cwd),
            "GIT_CONFIG_NOSYSTEM": "1",
        },
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stdout.strip()


@pytest.fixture
def clone(run, tmp_path):
    work = tmp_path / "work"
    splitter = work / "bootc-build/chunka/Containerfile.splitter"
    splitter.write_text("old\n")
    _git(tmp_path, "init", "-q", "--bare", "remote.git")
    _git(work, "init", "-q", "-b", "renovate/chunkah")
    _git(work, "add", ".")
    _git(work, "commit", "-q", "-m", "base")
    _git(work, "remote", "add", "origin", str(tmp_path / "remote.git"))
    _git(work, "push", "-q", "-u", "origin", "renovate/chunkah")
    return splitter


def test_changed_file_is_committed_and_pushed(run, clone, tmp_path):
    clone.write_text("new\n")
    result, _ = run(COMMIT, VERSION="v0.7.0")
    assert result.returncode == 0, result.stdout + result.stderr
    remote = tmp_path / "remote.git"
    assert _git(remote, "show", "renovate/chunkah:bootc-build/chunka/Containerfile.splitter") == "new"
    subject = _git(remote, "log", "-1", "--format=%s", "renovate/chunkah")
    assert subject == "chore(chunka): vendor Containerfile.splitter for v0.7.0"


def test_unchanged_file_adds_no_commit(run, clone, tmp_path):
    result, _ = run(COMMIT, VERSION="v0.7.0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _git(tmp_path / "remote.git", "rev-list", "--count", "renovate/chunkah") == "1"


# --- the committed copy ---------------------------------------------------------


def test_committed_splitter_is_the_reviewed_upstream_file():
    action = ACTION.read_text(encoding="utf-8")
    reviewed = re.findall(r'^\s*CHUNKAH_SHA256="([a-f0-9]{64})"$', action, re.M)
    assert len(reviewed) == 1
    upstream, pins = re.subn(
        rb"^(ARG CHUNKAH=quay\.io/coreos/chunkah:latest)@sha256:[a-f0-9]{64}$",
        rb"\1",
        SPLITTER.read_bytes(),
        flags=re.M,
    )
    assert pins <= 1
    assert hashlib.sha256(upstream).hexdigest() == reviewed[0], (
        "Containerfile.splitter differs from the reviewed release by more than "
        "the Renovate digest on its default chunkah image"
    )
