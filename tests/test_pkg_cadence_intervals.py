"""Executed coverage for the inline interval classifier in reusable-pkg-cadence.yml.

The ``Update churn counts and derive intervals`` step of
``.github/workflows/reusable-pkg-cadence.yml`` embeds a ~90-line Python program as
a heredoc. It is the sole producer of ``files/pkg-intervals.tsv``, which
``bootc-build/apply-pkg-intervals`` turns into ``user.update-interval`` xattrs and
chunkah turns into OCI layer groupings. A silent regression there mis-groups every
layer in every consumer image, and nothing else in the repository executes it.

These tests extract that heredoc from the workflow and run it against fixture
inputs, covering:

* the bootstrap heuristics used before four weeks of churn data exist,
* ``derive_interval`` thresholds once data is old enough (or ``force_reclassify``),
* rolling-window expiry and eviction of packages that left the image,
* change detection against the previous version snapshot,
* the shape of the three files written back into the consumer checkout.

The extraction helper also pins the contract the tests depend on (step name,
heredoc delimiter, hardcoded RPM query path) so a rename fails loudly here rather
than silently skipping coverage.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "reusable-pkg-cadence.yml"

STEP_NAME = "Update churn counts and derive intervals"
HEREDOC_OPEN = "python3 - <<'EOF'"
CURRENT_PKGS_PATH = "/tmp/current-pkgs.tsv"
DEFAULT_INTERVALS_FILE = "files/pkg-intervals.tsv"

TODAY = datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _workflow() -> dict:
    assert WORKFLOW_PATH.is_file(), f"Workflow not found: {WORKFLOW_PATH}"
    return yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))


def _step_run(step_name: str) -> str:
    """Return the ``run:`` body of a named step in the update-cadence job."""
    jobs = _workflow()["jobs"]
    steps = jobs["update-cadence"]["steps"]
    for step in steps:
        if step.get("name") == step_name:
            return step["run"]
    pytest.fail(f"No step named {step_name!r} in reusable-pkg-cadence.yml")


def extract_classifier_source() -> str:
    """Extract the heredoc Python program from the interval-derivation step."""
    run_body = _step_run(STEP_NAME)
    assert HEREDOC_OPEN in run_body, (
        f"Step {STEP_NAME!r} no longer opens a {HEREDOC_OPEN!r} heredoc; "
        "update this test to match the new invocation."
    )
    after_open = run_body.split(HEREDOC_OPEN, 1)[1]
    body, delimiter, _ = after_open.partition("\nEOF")
    assert delimiter, "Heredoc opened but never terminated by a lone EOF line"
    return textwrap.dedent(body).lstrip("\n")


def run_classifier(
    tmp_path: Path,
    current_pkgs: dict[str, str],
    *,
    versions: dict | None = None,
    churn: dict | None = None,
    intervals_file: str = DEFAULT_INTERVALS_FILE,
    force_reclassify: str = "false",
) -> subprocess.CompletedProcess:
    """Run the extracted classifier in an isolated consumer checkout."""
    source = extract_classifier_source()

    current_file = tmp_path / "current-pkgs.tsv"
    current_file.write_text(
        "".join(f"{name}\t{ver}\n" for name, ver in sorted(current_pkgs.items())),
        encoding="utf-8",
    )
    # The step reads a fixed path written by the preceding `rpm -qa` step. Redirect
    # it at a per-test file so tests stay hermetic and parallel-safe; the assertion
    # keeps the redirect honest if the workflow ever changes that path.
    assert CURRENT_PKGS_PATH in source, (
        f"Classifier no longer reads {CURRENT_PKGS_PATH!r}; update the redirect."
    )
    source = source.replace(CURRENT_PKGS_PATH, str(current_file))

    consumer_files = tmp_path / "consumer" / "files"
    consumer_files.mkdir(parents=True)
    if versions is not None:
        (consumer_files / "pkg-versions.json").write_text(
            json.dumps(versions), encoding="utf-8"
        )
    if churn is not None:
        (consumer_files / "pkg-churn.json").write_text(
            json.dumps(churn), encoding="utf-8"
        )

    script = tmp_path / "classifier.py"
    script.write_text(source, encoding="utf-8")

    env = {
        **os.environ,
        "INTERVALS_FILE": intervals_file,
        "FORCE_RECLASSIFY": force_reclassify,
    }
    result = subprocess.run(
        [sys.executable, str(script)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, f"Classifier failed:\n{result.stderr}"
    return result


def read_intervals(tmp_path: Path, intervals_file: str = DEFAULT_INTERVALS_FILE) -> dict[str, str]:
    text = (tmp_path / "consumer" / intervals_file).read_text(encoding="utf-8")
    entries = {}
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        name, interval = line.split("\t")
        entries[name] = interval
    return entries


def read_churn(tmp_path: Path) -> dict:
    return json.loads(
        (tmp_path / "consumer" / "files" / "pkg-churn.json").read_text(encoding="utf-8")
    )


def read_versions(tmp_path: Path) -> dict:
    return json.loads(
        (tmp_path / "consumer" / "files" / "pkg-versions.json").read_text(encoding="utf-8")
    )


def days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")


def churn_entry(changes: int, window_start: str, interval: str = "monthly") -> dict:
    return {"changes": changes, "window_start": window_start, "interval": interval}


class TestExtraction:
    """The heredoc contract these tests execute against."""

    def test_step_is_present_and_uses_a_quoted_heredoc(self):
        run_body = _step_run(STEP_NAME)
        assert HEREDOC_OPEN in run_body

    def test_step_receives_the_workflow_inputs_it_reads(self):
        jobs = _workflow()["jobs"]
        step = next(
            s for s in jobs["update-cadence"]["steps"] if s.get("name") == STEP_NAME
        )
        env = step.get("env", {})
        assert "INTERVALS_FILE" in env, "Classifier reads INTERVALS_FILE from the environment"
        assert "FORCE_RECLASSIFY" in env, "Classifier reads FORCE_RECLASSIFY from the environment"

    def test_extracted_source_compiles(self):
        compile(extract_classifier_source(), "pkg-cadence-classifier", "exec")


class TestBootstrapHeuristics:
    """Before four weeks of data exist, a package seen for the first time is
    classified by name: WEEKLY_PAT, then YEARLY_PAT, then QUARTERLY_PAT, else
    monthly. A recorded interval stands until the data window opens."""

    @pytest.mark.parametrize(
        ("package", "expected"),
        [
            ("tailscale", "weekly"),
            ("bootc", "weekly"),
            ("distrobox", "weekly"),
            ("ublue-update", "weekly"),
            ("google-noto-sans-fonts", "yearly"),
            ("liberation-mono-fonts", "yearly"),
            ("dejavu-sans-fonts", "yearly"),
            ("jetbrains-mono-fonts", "yearly"),
            ("linux-firmware", "quarterly"),
            ("iwlwifi-dvm-firmware", "quarterly"),
            ("atheros-firmware", "quarterly"),
            ("alsa-firmware", "quarterly"),
            ("bash", "monthly"),
            ("systemd", "monthly"),
        ],
    )
    def test_first_run_classifies_each_package_by_its_name(self, tmp_path, package, expected):
        run_classifier(tmp_path, {package: "1.0-1"})
        assert read_intervals(tmp_path)[package] == expected

    def test_first_sighting_is_recorded_in_churn_with_its_bootstrap_interval(self, tmp_path):
        run_classifier(tmp_path, {"tailscale": "1.0-1"})
        assert read_churn(tmp_path)["tailscale"]["interval"] == "weekly"

    def test_new_package_beside_an_existing_one_gets_its_own_heuristic(self, tmp_path):
        run_classifier(
            tmp_path,
            {"bash": "5.2-1", "tailscale": "1.0-1"},
            churn={"bash": churn_entry(0, days_ago(7), interval="monthly")},
        )
        intervals = read_intervals(tmp_path)
        assert intervals["tailscale"] == "weekly"
        assert intervals["bash"] == "monthly"

    def test_first_run_reports_no_reclassifications(self, tmp_path):
        # Assigning a first interval is not a reclassification.
        result = run_classifier(tmp_path, {"tailscale": "1.0-1", "bash": "5.2-1"})
        assert "Interval reclassifications: 0" in result.stdout

    def test_explicitly_empty_recorded_interval_falls_back_to_the_heuristic(self, tmp_path):
        # A churn file carrying an explicitly falsy interval for a package still in
        # the image is treated like a first sighting.
        run_classifier(
            tmp_path,
            {"tailscale": "1.0-1", "google-noto-sans-fonts": "1.0-1", "linux-firmware": "1.0-1"},
            churn={
                "tailscale": {"changes": 0, "window_start": days_ago(3), "interval": ""},
                "google-noto-sans-fonts": {"changes": 0, "window_start": days_ago(3), "interval": ""},
                "linux-firmware": {"changes": 0, "window_start": days_ago(3), "interval": ""},
            },
        )
        intervals = read_intervals(tmp_path)
        assert intervals["tailscale"] == "weekly"
        assert intervals["google-noto-sans-fonts"] == "yearly"
        assert intervals["linux-firmware"] == "quarterly"

    def test_font_heuristic_is_checked_before_the_firmware_heuristic(self, tmp_path):
        run_classifier(
            tmp_path,
            {"linux-firmware-fonts": "1.0-1"},
            churn={"linux-firmware-fonts": {"changes": 0, "window_start": days_ago(3), "interval": ""}},
        )
        assert read_intervals(tmp_path)["linux-firmware-fonts"] == "yearly"

    def test_existing_interval_is_preserved_before_the_data_window_opens(self, tmp_path):
        run_classifier(
            tmp_path,
            {"bash": "5.2-1"},
            churn={"bash": churn_entry(9, days_ago(7), interval="quarterly")},
        )
        # Only one week of data: the recorded interval stands, despite 9 changes.
        assert read_intervals(tmp_path)["bash"] == "quarterly"


class TestDerivedIntervals:
    """Once four weeks of data exist, observed churn decides the interval."""

    @pytest.mark.parametrize(
        ("changes", "expected"),
        [(0, "yearly"), (1, "quarterly"), (2, "monthly"), (7, "monthly"), (8, "weekly"), (20, "weekly")],
    )
    def test_derive_interval_thresholds(self, tmp_path, changes, expected):
        run_classifier(
            tmp_path,
            {"bash": "5.2-1"},
            versions={"bash": {"version": "5.2-1", "last_seen": days_ago(28)}},
            churn={"bash": churn_entry(changes, days_ago(28))},
        )
        assert read_intervals(tmp_path)["bash"] == expected

    def test_force_reclassify_overrides_the_four_week_wait(self, tmp_path):
        run_classifier(
            tmp_path,
            {"tailscale": "1.0-1"},
            versions={"tailscale": {"version": "1.0-1", "last_seen": days_ago(3)}},
            churn={"tailscale": churn_entry(0, days_ago(3), interval="weekly")},
            force_reclassify="true",
        )
        # No observed churn, so the weekly bootstrap guess is demoted to yearly.
        assert read_intervals(tmp_path)["tailscale"] == "yearly"

    def test_reclassification_is_reported_on_stdout(self, tmp_path):
        result = run_classifier(
            tmp_path,
            {"bash": "5.2-1"},
            versions={"bash": {"version": "5.2-1", "last_seen": days_ago(30)}},
            churn={"bash": churn_entry(10, days_ago(30), interval="yearly")},
        )
        assert "bash: yearly → weekly" in result.stdout
        assert "Interval reclassifications: 1" in result.stdout


class TestChurnAccounting:
    """The rolling 90-day window is the classifier's only memory."""

    def test_version_change_increments_the_change_count(self, tmp_path):
        run_classifier(
            tmp_path,
            {"bash": "5.3-1"},
            versions={"bash": {"version": "5.2-1", "last_seen": days_ago(7)}},
            churn={"bash": churn_entry(2, days_ago(7))},
        )
        assert read_churn(tmp_path)["bash"]["changes"] == 3

    def test_unchanged_version_does_not_increment(self, tmp_path):
        run_classifier(
            tmp_path,
            {"bash": "5.2-1"},
            versions={"bash": {"version": "5.2-1", "last_seen": days_ago(7)}},
            churn={"bash": churn_entry(2, days_ago(7))},
        )
        assert read_churn(tmp_path)["bash"]["changes"] == 2

    def test_first_sighting_is_not_counted_as_churn(self, tmp_path):
        result = run_classifier(tmp_path, {"bash": "5.2-1", "systemd": "257-1"})
        assert "Changed since last snapshot: 0 packages" in result.stdout
        assert read_churn(tmp_path)["bash"]["changes"] == 0

    def test_only_change_dates_older_than_ninety_days_expire(self, tmp_path):
        entry = churn_entry(3, days_ago(200))
        entry["change_dates"] = [days_ago(91), days_ago(90), days_ago(7)]
        run_classifier(
            tmp_path,
            {"bash": "5.3-1"},
            versions={"bash": {"version": "5.2-1", "last_seen": days_ago(7)}},
            churn={"bash": entry},
        )
        result = read_churn(tmp_path)["bash"]
        assert result["change_dates"] == [days_ago(90), days_ago(7), TODAY]
        assert result["changes"] == 3
        assert result["window_start"] == days_ago(200)

    def test_count_only_entry_is_spread_since_window_start(self, tmp_path):
        run_classifier(
            tmp_path,
            {"bash": "5.2-1"},
            versions={"bash": {"version": "5.2-1", "last_seen": days_ago(7)}},
            churn={"bash": churn_entry(4, days_ago(120), interval="monthly")},
        )
        entry = read_churn(tmp_path)["bash"]
        # Spread over 120 days: the change 90 days ago is still inside the window.
        assert entry["change_dates"] == [days_ago(90), days_ago(60), days_ago(30), TODAY]
        assert entry["changes"] == 4

    def test_package_dropped_from_the_image_is_evicted_from_churn(self, tmp_path):
        run_classifier(
            tmp_path,
            {"bash": "5.2-1"},
            versions={"removed-pkg": {"version": "1.0-1", "last_seen": days_ago(7)}},
            churn={
                "bash": churn_entry(1, days_ago(7)),
                "removed-pkg": churn_entry(5, days_ago(7)),
            },
        )
        churn = read_churn(tmp_path)
        assert "removed-pkg" not in churn
        assert "removed-pkg" not in read_intervals(tmp_path)

    def test_churn_file_is_written_sorted(self, tmp_path):
        run_classifier(tmp_path, {"zsh": "5.9-1", "bash": "5.2-1", "fish": "3.7-1"})
        assert list(read_churn(tmp_path)) == ["bash", "fish", "zsh"]


class TestWrittenFiles:
    """The three files handed back to the consumer repo."""

    def test_versions_snapshot_records_version_and_last_seen(self, tmp_path):
        run_classifier(tmp_path, {"bash": "5.2-1"})
        assert read_versions(tmp_path) == {"bash": {"version": "5.2-1", "last_seen": TODAY}}

    def test_intervals_file_carries_a_do_not_edit_header(self, tmp_path):
        run_classifier(tmp_path, {"bash": "5.2-1"})
        text = (tmp_path / "consumer" / DEFAULT_INTERVALS_FILE).read_text(encoding="utf-8")
        first_line = text.splitlines()[0]
        assert first_line.startswith("#")
        assert "do not edit by hand" in first_line
        assert text.endswith("\n")

    def test_intervals_entries_are_sorted_by_package_name(self, tmp_path):
        run_classifier(tmp_path, {"zsh": "5.9-1", "bash": "5.2-1", "fish": "3.7-1"})
        assert list(read_intervals(tmp_path)) == ["bash", "fish", "zsh"]

    def test_entry_count_is_reported_on_stdout(self, tmp_path):
        result = run_classifier(tmp_path, {"bash": "5.2-1", "zsh": "5.9-1"})
        assert "Written 2 entries to" in result.stdout

    def test_custom_intervals_path_is_honoured_and_parents_created(self, tmp_path):
        run_classifier(
            tmp_path,
            {"bash": "5.2-1"},
            intervals_file="build/cadence/intervals.tsv",
        )
        assert read_intervals(tmp_path, "build/cadence/intervals.tsv") == {"bash": "monthly"}

    def test_malformed_rpm_query_lines_are_skipped(self, tmp_path):
        current_file = tmp_path / "current-pkgs.tsv"
        source = extract_classifier_source().replace(CURRENT_PKGS_PATH, str(current_file))
        (tmp_path / "consumer" / "files").mkdir(parents=True)
        current_file.write_text("bash\t5.2-1\ngarbage-without-a-tab\n", encoding="utf-8")
        script = tmp_path / "classifier.py"
        script.write_text(source, encoding="utf-8")

        result = subprocess.run(
            [sys.executable, str(script)],
            cwd=tmp_path,
            env={**os.environ, "INTERVALS_FILE": DEFAULT_INTERVALS_FILE},
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert read_intervals(tmp_path) == {"bash": "monthly"}


# ---------------------------------------------------------------------------
# Multi-run workflow harness & state persistence tests
# ---------------------------------------------------------------------------

DATETIME_IMPORT = "from datetime import datetime, timedelta"
MOCK_GH_SCRIPT = """#!/usr/bin/env python3
import json
import os
import sys
from pathlib import Path

prs_path = Path(os.environ["MOCK_GH_PRS_FILE"])
log_path = Path(os.environ["MOCK_GH_LOG_FILE"])
args = sys.argv[1:]
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")

prs = json.loads(prs_path.read_text(encoding="utf-8")) if prs_path.exists() else []

if args[:2] == ["pr", "list"]:
    head = base = state = None
    i = 2
    while i < len(args):
        if args[i] == "--head":
            head = args[i + 1]
            i += 2
        elif args[i] == "--base":
            base = args[i + 1]
            i += 2
        elif args[i] == "--state":
            state = args[i + 1]
            i += 2
        else:
            i += 1
    matches = [
        p for p in prs
        if (head is None or p["head"] == head)
        and (base is None or p["base"] == base)
        and (state is None or p["state"] == state)
        and not p.get("isCrossRepository", False)
    ]
    if matches:
        print(matches[0]["number"])
    sys.exit(0)

if args[:2] == ["pr", "create"]:
    head = base = title = ""
    i = 2
    while i < len(args):
        if args[i] == "--head":
            head = args[i + 1]
            i += 2
        elif args[i] == "--base":
            base = args[i + 1]
            i += 2
        elif args[i] == "--title":
            title = args[i + 1]
            i += 2
        else:
            i += 1
    number = max((p["number"] for p in prs), default=0) + 1
    prs.append(
        {
            "number": number,
            "head": head,
            "base": base,
            "title": title,
            "state": "open",
            "isCrossRepository": False,
        }
    )
    prs_path.write_text(json.dumps(prs), encoding="utf-8")
    print(f"https://github.com/example/consumer/pull/{number}")
    sys.exit(0)

if args[:2] == ["pr", "close"]:
    for p in prs:
        if p["number"] == int(args[2]):
            p["state"] = "closed"
    prs_path.write_text(json.dumps(prs), encoding="utf-8")
    sys.exit(0)

sys.stderr.write(f"mock gh: unexpected args {args!r}\\n")
sys.exit(1)
"""


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed (rc={result.returncode}):\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
    return result


def _parse_intervals_text(text: str) -> dict[str, str]:
    entries = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        name, interval = line.split("\t")
        entries[name] = interval
    return entries


class CadenceRepoHarness:
    """Executes the real reusable-pkg-cadence.yml steps across consecutive runs
    against a local bare git remote and a mock ``gh`` binary."""

    SKIPPED_STEPS = {
        "Generate mergeraptor token",
        "Checkout consumer repo",
        "Query installed RPMs from stable image",
    }

    def __init__(
        self,
        root: Path,
        *,
        target_branch: str = "main",
        repo: str = "example/consumer",
        intervals_file: str = DEFAULT_INTERVALS_FILE,
    ) -> None:
        self.root = root
        self.target_branch = target_branch
        self.repo = repo
        self.intervals_file = intervals_file
        self.origin = root / "origin.git"
        self.prs_file = root / "prs.json"
        self.gh_log_file = root / "gh.log"
        self.bin_dir = root / "bin"
        self.run_count = 0

        self.bin_dir.mkdir(parents=True, exist_ok=True)
        mock_gh = self.bin_dir / "gh"
        mock_gh.write_text(MOCK_GH_SCRIPT, encoding="utf-8")
        mock_gh.chmod(0o755)
        self.prs_file.write_text("[]", encoding="utf-8")
        self.gh_log_file.write_text("", encoding="utf-8")

        _git(root, "init", "--bare", "-q", str(self.origin))
        seed = root / "seed"
        _git(root, "clone", "-q", str(self.origin), str(seed))
        _git(seed, "config", "user.name", "test")
        _git(seed, "config", "user.email", "test@example.com")
        (seed / "README.md").write_text("consumer repo\n", encoding="utf-8")
        _git(seed, "add", "README.md")
        _git(seed, "commit", "-q", "-m", "initial commit")
        _git(seed, "push", "-q", "origin", f"HEAD:refs/heads/{self.target_branch}")

    def seed_target_files(self, files: dict[str, str]) -> None:
        """Commit fixture files directly onto ``target_branch`` in the bare remote."""
        work = self.root / f"seed-extra-{self.run_count}"
        _git(self.root, "clone", "-q", "--branch", self.target_branch, str(self.origin), str(work))
        _git(work, "config", "user.name", "test")
        _git(work, "config", "user.email", "test@example.com")
        for rel_path, content in files.items():
            dest = work / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            _git(work, "add", rel_path)
        _git(work, "commit", "-q", "-m", "seed cadence files")
        _git(work, "push", "-q", "origin", f"HEAD:refs/heads/{self.target_branch}")

    def _substitute(self, text: str, force_reclassify: str) -> str:
        replacements = {
            "${{ inputs.repo }}": self.repo,
            "${{ inputs.intervals_file }}": self.intervals_file,
            "${{ inputs.target_branch }}": self.target_branch,
            "${{ inputs.force_reclassify }}": force_reclassify,
            "${{ steps.app-token.outputs.token }}": "mock-token",
        }
        for needle, value in replacements.items():
            text = text.replace(needle, value)
        return text

    def read_branch_file(self, branch: str, rel_path: str) -> str | None:
        res = _git(self.origin, "show", f"refs/heads/{branch}:{rel_path}", check=False)
        return res.stdout if res.returncode == 0 else None

    def branch_sha(self, branch: str) -> str | None:
        res = _git(self.origin, "rev-parse", "--verify", f"refs/heads/{branch}", check=False)
        return res.stdout.strip() if res.returncode == 0 else None

    def prs(self) -> list[dict]:
        return json.loads(self.prs_file.read_text(encoding="utf-8"))

    def run_workflow(
        self,
        run_date: str,
        pkgs: dict[str, str],
        *,
        auto_merge_prs: bool = True,
        force_reclassify: str = "false",
    ) -> dict:
        """Simulate a fresh GitHub Actions runner executing ``update-cadence``."""
        self.run_count += 1
        run_dir = self.root / f"run-{self.run_count:02d}"
        run_dir.mkdir()
        consumer_dir = run_dir / "consumer"
        _git(
            run_dir,
            "clone",
            "-q",
            "--depth=1",
            "--branch",
            self.target_branch,
            str(self.origin),
            str(consumer_dir),
        )

        current_file = run_dir / "current-pkgs.tsv"
        current_file.write_text(
            "".join(f"{name}\t{ver}\n" for name, ver in sorted(pkgs.items())),
            encoding="utf-8",
        )

        prs_before = len(self.prs())
        steps = _workflow()["jobs"]["update-cadence"]["steps"]
        step_outputs: dict[str, dict[str, str]] = {}

        base_env = {
            **os.environ,
            "PATH": f"{self.bin_dir}:{os.environ['PATH']}",
            "MOCK_GH_PRS_FILE": str(self.prs_file),
            "MOCK_GH_LOG_FILE": str(self.gh_log_file),
        }

        for idx, step in enumerate(steps):
            name = step.get("name", f"step-{idx}")
            if name in self.SKIPPED_STEPS:
                continue

            condition = step.get("if")
            if condition is not None:
                expected = {
                    f"steps.changes.outputs.changed == '{v}'": v for v in ("true", "false")
                }
                assert condition in expected, (
                    f"Unexpected step condition {condition!r} on {name!r}; update harness."
                )
                if step_outputs.get("changes", {}).get("changed") != expected[condition]:
                    continue

            step_env = dict(base_env)
            for k, v in (step.get("env") or {}).items():
                step_env[k] = self._substitute(str(v), force_reclassify)

            out_file = run_dir / f"step-{idx}.out"
            out_file.write_text("", encoding="utf-8")
            step_env["GITHUB_OUTPUT"] = str(out_file)

            if name == STEP_NAME:
                source = extract_classifier_source()
                assert CURRENT_PKGS_PATH in source
                assert DATETIME_IMPORT in source
                source = source.replace(CURRENT_PKGS_PATH, str(current_file))
                clock_shim = textwrap.dedent(
                    f"""\
                    from datetime import datetime as _real_datetime, timedelta
                    class datetime(_real_datetime):
                        @classmethod
                        def utcnow(cls):
                            return _real_datetime.strptime({run_date!r}, '%Y-%m-%d')
                    """
                )
                source = source.replace(DATETIME_IMPORT, clock_shim, 1)
                script = run_dir / "classifier.py"
                script.write_text(source, encoding="utf-8")
                res = subprocess.run(
                    [sys.executable, str(script)],
                    cwd=run_dir,
                    env=step_env,
                    capture_output=True,
                    text=True,
                )
            else:
                run_script = self._substitute(step["run"], force_reclassify)
                res = subprocess.run(
                    ["bash", "-c", run_script],
                    cwd=run_dir,
                    env=step_env,
                    capture_output=True,
                    text=True,
                )

            assert res.returncode == 0, (
                f"Run {self.run_count} ({run_date}) step {name!r} failed "
                f"(rc={res.returncode}):\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
            )

            step_id = step.get("id")
            if step_id:
                parsed: dict[str, str] = {}
                for line in out_file.read_text(encoding="utf-8").splitlines():
                    if "=" in line:
                        k, v = line.split("=", 1)
                        parsed[k] = v
                step_outputs[step_id] = parsed

        pr_branch = f"cadence/update-intervals-{self.target_branch}"
        state_branch = f"cadence/state-{self.target_branch}"
        prs_after = self.prs()
        pr_opened = len(prs_after) > prs_before

        if auto_merge_prs:
            open_pr = next(
                (p for p in prs_after if p["head"] == pr_branch and p["state"] == "open"),
                None,
            )
            if open_pr is not None:
                pr_sha = self.branch_sha(pr_branch)
                assert pr_sha is not None
                _git(self.origin, "update-ref", f"refs/heads/{self.target_branch}", pr_sha)
                open_pr["state"] = "merged"
                self.prs_file.write_text(json.dumps(prs_after), encoding="utf-8")

        state_churn_raw = self.read_branch_file(state_branch, "files/pkg-churn.json")
        state_versions_raw = self.read_branch_file(state_branch, "files/pkg-versions.json")
        target_intervals_raw = self.read_branch_file(self.target_branch, self.intervals_file)

        return {
            "changed": step_outputs.get("changes", {}).get("changed"),
            "pr_opened": pr_opened,
            "total_prs": len(prs_after),
            "state_sha": self.branch_sha(state_branch),
            "state_churn": json.loads(state_churn_raw) if state_churn_raw else None,
            "state_versions": json.loads(state_versions_raw) if state_versions_raw else None,
            "target_intervals": (
                _parse_intervals_text(target_intervals_raw) if target_intervals_raw else None
            ),
        }


class TestMultiRunStatePersistence:
    """Consecutive workflow runs persist churn and version state across runs
    without opening extra PRs when intervals are unchanged."""

    def test_thirteen_weekly_runs_promote_weekly_changer_without_extra_prs(self, tmp_path):
        harness = CadenceRepoHarness(tmp_path)
        start = datetime(2026, 1, 4)

        results = []
        for week in range(13):
            run_date = (start + timedelta(days=7 * week)).strftime("%Y-%m-%d")
            pkgs = {"foo": f"1.{week}-1", "bar": "1.0-1"}
            results.append(harness.run_workflow(run_date, pkgs, auto_merge_prs=True))

        # Run 0 (week 0): bootstrap creates pkg-intervals.tsv and opens initial PR.
        assert results[0]["changed"] == "true"
        assert results[0]["pr_opened"] is True
        assert results[0]["target_intervals"] == {"foo": "monthly", "bar": "monthly"}

        # Runs 1..3 (weeks 1..3): no interval changes -> no PRs, yet state branch saves every count.
        for week in (1, 2, 3):
            assert results[week]["changed"] == "false"
            assert results[week]["pr_opened"] is False
            assert results[week]["state_churn"]["foo"]["changes"] == week
            assert results[week]["state_versions"]["foo"]["version"] == f"1.{week}-1"

        # Run 4 (week 4): 4 weeks of data reached -> bar demotes monthly -> yearly (PR #2).
        assert results[4]["changed"] == "true"
        assert results[4]["pr_opened"] is True
        assert results[4]["target_intervals"] == {"foo": "monthly", "bar": "yearly"}
        assert results[4]["state_churn"]["foo"]["changes"] == 4

        # Runs 5..7 (weeks 5..7): foo counts 5, 6, 7 -> still monthly, no PRs opened.
        for week in (5, 6, 7):
            assert results[week]["changed"] == "false"
            assert results[week]["pr_opened"] is False
            assert results[week]["state_churn"]["foo"]["changes"] == week

        # Run 8 (week 8, 8th change): foo reaches threshold (>= 8) -> weekly (PR #3).
        assert results[8]["changed"] == "true"
        assert results[8]["pr_opened"] is True
        assert results[8]["target_intervals"] == {"foo": "weekly", "bar": "yearly"}
        assert results[8]["state_churn"]["foo"]["changes"] == 8

        # Runs 9..12: intervals stay weekly/yearly -> no extra PRs, counts continue to 12.
        for week in (9, 10, 11, 12):
            assert results[week]["changed"] == "false"
            assert results[week]["pr_opened"] is False
            assert results[week]["state_churn"]["foo"]["changes"] == week

        assert results[-1]["total_prs"] == 3
        assert results[-1]["target_intervals"] == {"foo": "weekly", "bar": "yearly"}

    def test_weekly_changer_stays_weekly_past_the_ninety_day_window(self, tmp_path):
        harness = CadenceRepoHarness(tmp_path)
        start = datetime(2026, 1, 4)

        results = []
        for week in range(27):
            run_date = (start + timedelta(days=7 * week)).strftime("%Y-%m-%d")
            results.append(harness.run_workflow(run_date, {"foo": f"1.{week}-1"}))

        assert [r["target_intervals"]["foo"] for r in results[8:]] == ["weekly"] * 19
        # 90 days holds the 13 most recent weekly changes.
        assert results[-1]["state_churn"]["foo"]["changes"] == 13
        assert results[-1]["total_prs"] == 2

    def test_open_pr_is_closed_when_intervals_return_to_target(self, tmp_path):
        harness = CadenceRepoHarness(tmp_path)
        harness.run_workflow("2026-01-04", {"foo": "1.0-1"})
        # Forced reclassification with no churn proposes monthly -> yearly.
        opened = harness.run_workflow(
            "2026-01-11", {"foo": "1.0-1"}, auto_merge_prs=False, force_reclassify="true"
        )
        assert opened["pr_opened"] is True
        # Two changes derive monthly again, which is what main already has.
        harness.run_workflow(
            "2026-01-18", {"foo": "2.0-1"}, auto_merge_prs=False, force_reclassify="true"
        )
        assert harness.prs()[-1]["state"] == "open"  # quarterly: still differs
        back = harness.run_workflow(
            "2026-01-25", {"foo": "3.0-1"}, auto_merge_prs=False, force_reclassify="true"
        )
        assert back["changed"] == "false"
        assert [p["state"] for p in harness.prs()] == ["merged", "closed"]

    def test_counts_survive_when_open_pr_is_not_merged(self, tmp_path):
        harness = CadenceRepoHarness(tmp_path)
        start = datetime(2026, 1, 4)

        # Bootstrap and merge initial PR so main tracks files/pkg-intervals.tsv.
        r0 = harness.run_workflow(
            start.strftime("%Y-%m-%d"),
            {"foo": "1.0-1", "bar": "1.0-1"},
            auto_merge_prs=True,
        )
        assert r0["total_prs"] == 1

        # Subsequent runs leave any opened PR unmerged; counts must still reach 12
        # and foo must become weekly on the PR branch without opening duplicate PRs.
        for week in range(1, 13):
            run_date = (start + timedelta(days=7 * week)).strftime("%Y-%m-%d")
            last = harness.run_workflow(
                run_date,
                {"foo": f"1.{week}-1", "bar": "1.0-1"},
                auto_merge_prs=False,
            )

        assert last["state_churn"]["foo"]["changes"] == 12
        assert last["state_churn"]["foo"]["interval"] == "weekly"
        # Only 1 new PR opened (at week 4, updated in place through week 12).
        assert last["total_prs"] == 2
        pr_intervals = _parse_intervals_text(
            harness.read_branch_file("cadence/update-intervals-main", DEFAULT_INTERVALS_FILE)
        )
        assert pr_intervals == {"foo": "weekly", "bar": "yearly"}

    def test_fallback_to_target_branch_when_state_branch_is_absent(self, tmp_path):
        """Existing consumers with no cadence/state-* branch yet read counts from
        target_branch on the first run and persist to the state branch thereafter."""
        harness = CadenceRepoHarness(tmp_path)
        harness.seed_target_files(
            {
                "files/pkg-versions.json": json.dumps(
                    {"foo": {"version": "1.0-1", "last_seen": "2026-01-01"}}
                )
                + "\n",
                "files/pkg-churn.json": json.dumps(
                    {"foo": {"changes": 6, "window_start": "2026-01-01", "interval": "monthly"}}
                )
                + "\n",
                DEFAULT_INTERVALS_FILE: (
                    "# name\tinterval\t# maintained by reusable-pkg-cadence workflow — do not edit by hand\n"
                    "foo\tmonthly\n"
                ),
            }
        )
        assert harness.branch_sha("cadence/state-main") is None

        # Run 1: falls back to main (6 -> 7 changes), still monthly, no PR, creates state branch.
        r1 = harness.run_workflow("2026-02-08", {"foo": "2.0-1"}, auto_merge_prs=True)
        assert r1["changed"] == "false"
        assert r1["pr_opened"] is False
        assert r1["state_churn"]["foo"]["changes"] == 7
        assert r1["state_versions"]["foo"]["version"] == "2.0-1"

        # Run 2: restores 7 from state branch -> 8 changes -> promotes to weekly and opens PR.
        r2 = harness.run_workflow("2026-02-15", {"foo": "3.0-1"}, auto_merge_prs=True)
        assert r2["changed"] == "true"
        assert r2["pr_opened"] is True
        assert r2["state_churn"]["foo"]["changes"] == 8
        assert r2["target_intervals"] == {"foo": "weekly"}

    def test_unchanged_state_skips_noop_state_commit(self, tmp_path):
        harness = CadenceRepoHarness(tmp_path)
        r1 = harness.run_workflow("2026-03-01", {"foo": "1.0-1"}, auto_merge_prs=True)
        r2 = harness.run_workflow("2026-03-01", {"foo": "1.0-1"}, auto_merge_prs=True)

        assert r1["state_sha"] is not None
        assert r2["state_sha"] == r1["state_sha"]
        assert r2["changed"] == "false"
        assert r2["total_prs"] == 1

    def test_custom_target_branch_uses_matching_state_branch(self, tmp_path):
        harness = CadenceRepoHarness(tmp_path, target_branch="release/v1")
        r1 = harness.run_workflow("2026-03-01", {"foo": "1.0-1"}, auto_merge_prs=True)
        r2 = harness.run_workflow("2026-03-08", {"foo": "2.0-1"}, auto_merge_prs=True)

        assert r1["state_sha"] is not None
        assert harness.branch_sha("cadence/state-release/v1") == r2["state_sha"]
        assert harness.branch_sha("cadence/state-main") is None
        assert r2["state_churn"]["foo"]["changes"] == 1
        assert r2["changed"] == "false"

    def test_restore_fails_loudly_when_origin_is_unreachable(self, tmp_path):
        """A network/auth failure on git ls-remote must fail the step instead of
        silently falling back to stale target_branch state."""
        consumer = tmp_path / "consumer"
        consumer.mkdir()
        _git(consumer, "init", "-q")
        _git(consumer, "remote", "add", "origin", str(tmp_path / "nonexistent.git"))

        restore_script = _step_run("Restore cadence state")
        res = subprocess.run(
            ["bash", "-c", restore_script],
            cwd=tmp_path,
            env={**os.environ, "TARGET_BRANCH": "main"},
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0


@pytest.mark.parametrize("partial_output", ["", "bash\t5.2-1\n"], ids=["no-output", "partial-output"])
def test_failed_package_query_stops_the_run(tmp_path, partial_output):
    """A failed query must not reach the classifier, which evicts absent packages."""
    podman = tmp_path / "podman"
    podman.write_text(
        f"#!/bin/bash\n[[ $1 == pull ]] && exit 0\nprintf '{partial_output}'\nexit 125\n",
        encoding="utf-8",
    )
    podman.chmod(0o755)
    script = _step_run("Query installed RPMs from stable image")
    assert CURRENT_PKGS_PATH in script
    script = script.replace(CURRENT_PKGS_PATH, str(tmp_path / "current-pkgs.tsv"))
    script = script.replace("${{ inputs.image }}", "example/image:stable")

    # GitHub runs a step that sets no shell with bash -e, without pipefail.
    result = subprocess.run(
        ["bash", "-e", "-c", script],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 125, result.stdout + result.stderr
