"""Keep the scanner programs our actions download from going stale unnoticed.

Renovate updates ``anchore/sbom-action`` and ``trivy-action``, but not the Syft
and Trivy versions they are told to install.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).parents[1]
SCAN_IMAGE = REPO_ROOT / "bootc-build" / "scan-image" / "action.yml"


def _syft_manager():
    lines = (REPO_ROOT / ".github" / "renovate.json5").read_text().splitlines()
    config = json.loads("\n".join(line for line in lines if not line.lstrip().startswith("//")))
    (manager,) = [m for m in config["customManagers"] if m.get("depNameTemplate") == "anchore/syft"]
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


def test_renovate_tracks_every_syft_version():
    manager = _syft_manager()
    files = _syft_files()
    assert files
    for path in files:
        rel = path.relative_to(REPO_ROOT).as_posix()
        assert any(_pattern(p.strip("/")).search(rel) for p in manager["managerFilePatterns"]), rel
        matches = [m for s in manager["matchStrings"] for m in _pattern(s).finditer(path.read_text())]
        assert len(matches) == path.read_text().count("download-syft@"), rel
