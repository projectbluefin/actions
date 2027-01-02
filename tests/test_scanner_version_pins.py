"""Check how Renovate tracks the scanner tools and their versions."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parents[1]
SCAN_IMAGE = REPO_ROOT / "bootc-build" / "scan-image" / "action.yml"


def _renovate_config():
    lines = (REPO_ROOT / ".github" / "renovate.json5").read_text().splitlines()
    return json.loads("\n".join(line for line in lines if not line.lstrip().startswith("//")))


def _syft_manager():
    (manager,) = [m for m in _renovate_config()["customManagers"] if m.get("depNameTemplate") == "anchore/syft"]
    return manager


def _pattern(regex):
    return re.compile(regex.replace("(?<", "(?P<"))


def _syft_files():
    files = [*REPO_ROOT.glob("bootc-build/**/action.yml"), *REPO_ROOT.glob(".github/workflows/*.yml")]
    return [f for f in files if "download-syft@" in f.read_text()]


def test_both_trivy_steps_pin_the_same_version():
    steps = yaml.safe_load(SCAN_IMAGE.read_text())["runs"]["steps"]
    versions = [s["with"].get("version") for s in steps if "trivy-action@" in s.get("uses", "")]
    assert len(versions) == 2
    assert versions[0] and versions[0] == versions[1]


@pytest.mark.parametrize("package", ["aquasecurity/trivy-action", "aquasecurity/trivy"])
def test_renovate_accepts_undated_trivy_git_tags_for_manual_review(package):
    rules = _renovate_config()["packageRules"]
    (rule,) = [r for r in rules if package in r.get("matchPackageNames", [])]
    assert rule["matchPackageNames"] == [package]
    assert rule["overrideDatasource"] == "git-tags"
    assert rule["minimumReleaseAgeBehaviour"] == "timestamp-optional"
    assert rule["overridePackageName"] == f"https://github.com/{package}.git"

    (review,) = [r for r in rules if package in r.get("matchDepNames", [])]
    assert rules.index(review) > rules.index(rule)
    assert review["matchManagers"] == ["github-actions"]
    assert review["groupName"] == "trivy scanner"
    assert review["automerge"] is False
    assert "needs-owner-merge" in review["addLabels"]


def test_renovate_tracks_every_syft_version():
    manager = _syft_manager()
    files = _syft_files()
    assert files
    for path in files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        assert any(_pattern(p.strip("/")).search(rel) for p in manager["managerFilePatterns"]), rel
        matches = [m for s in manager["matchStrings"] for m in _pattern(s).finditer(path.read_text())]
        assert len(matches) == path.read_text().count("download-syft@"), rel
