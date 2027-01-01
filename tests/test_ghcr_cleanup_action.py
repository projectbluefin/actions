"""Tests and drift guards for bootc-build/ghcr-cleanup action.

Guards against destructive regressions in GHCR container image pruning:
1. Pinned SHA: third-party action dataaxiom/ghcr-cleanup-action must stay pinned
   to a full 40-character commit SHA to prevent supply-chain compromises.
2. Safe retention defaults: keep-n-tagged and keep-n-untagged must be >= 1, and
   older-than must be non-empty, preventing accidental deletion of live images.
3. Input forwarding: every input declared on the composite action must be
   forwarded to the wrapped cleanup step.
4. Release-tag retention: the org-wide workflow must preserve the channel,
   dated release, Fedora-version and full commit-SHA tags a promote or
   rollback points at, and must preview (dry-run) scheduled deletions.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

yaml = pytest.importorskip("yaml")

REPO_ROOT = Path(__file__).resolve().parent.parent
ACTION_PATH = REPO_ROOT / "bootc-build" / "ghcr-cleanup" / "action.yml"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ghcr-cleanup.yml"

PINNED_ACTION_PATTERN = re.compile(r"^dataaxiom/ghcr-cleanup-action@[0-9a-f]{40}$")


def load_action_manifest(path: Path = ACTION_PATH) -> dict[str, Any]:
    """Load and parse the composite action YAML manifest."""
    assert path.is_file(), f"Action file not found: {path}"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def get_cleanup_step(manifest: dict[str, Any]) -> dict[str, Any]:
    """Extract the dataaxiom/ghcr-cleanup-action step from the composite action."""
    assert manifest.get("runs", {}).get("using") == "composite", "Action must be composite"
    steps = manifest.get("runs", {}).get("steps", [])
    assert steps, "Action must contain at least one step"
    for step in steps:
        uses = step.get("uses", "")
        if "dataaxiom/ghcr-cleanup-action" in uses:
            return step
    pytest.fail("No step found using dataaxiom/ghcr-cleanup-action")


def validate_uses_ref(uses_ref: str) -> None:
    """Assert that the third-party action is pinned to a full 40-character hex SHA."""
    if not PINNED_ACTION_PATTERN.match(uses_ref):
        raise ValueError(
            f"Third-party action '{uses_ref}' must match pattern "
            f"'{PINNED_ACTION_PATTERN.pattern}' (pinned to a full 40-char SHA)."
        )


def validate_retention_defaults(inputs: dict[str, Any]) -> None:
    """Assert that retention count defaults are >= 1 and older-than is non-empty."""
    for count_key in ("keep-n-tagged", "keep-n-untagged"):
        assert count_key in inputs, f"Declared inputs must include '{count_key}'"
        default_val = inputs[count_key].get("default")
        assert default_val is not None, f"Input '{count_key}' must declare a default"
        try:
            int_val = int(default_val)
        except (ValueError, TypeError) as err:
            raise ValueError(
                f"Input '{count_key}' default must parse as an integer: {default_val!r}"
            ) from err
        if int_val < 1:
            raise ValueError(
                f"Input '{count_key}' default must be >= 1 to prevent destructive pruning; got {int_val}"
            )

    assert "older-than" in inputs, "Declared inputs must include 'older-than'"
    older_than = inputs["older-than"].get("default")
    assert older_than is not None, "Input 'older-than' must declare a default"
    if not str(older_than).strip():
        raise ValueError("Input 'older-than' default must not be empty")


def validate_input_forwarding(inputs: dict[str, Any], step_with: dict[str, Any]) -> None:
    """Assert that every input declared in the action is forwarded to the wrapped step."""
    forwarded_values = [str(v) for v in step_with.values()]
    for input_name in inputs:
        expected_ref = f"inputs.{input_name}"
        forwarded = any(expected_ref in val for val in forwarded_values)
        if not forwarded:
            raise ValueError(
                f"Declared input '{input_name}' is not forwarded to wrapped step with: block. "
                f"Expected expression referencing '{expected_ref}'."
            )


# Tags a promote or rollback can still point at. The org-wide cleanup must
# never delete these.
PROTECTED_TAG_SAMPLES = (
    "latest",
    "stable",
    "stable-daily",
    "gts",
    "lts",
    "lts-hwe",
    "lts-testing",
    "lts-hwe-testing",
    "10",
    "10-hwe",
    "10-testing",
    "10-hwe-testing",
    "stream10-hwe",
    "stream10-testing",
    "stream10-hwe-testing",
    "stream10",
    "10-testing-50",
    "10-hwe-testing-50",
    "stream10-testing-50",
    "stream10-hwe-testing-50",
    "lts-amd64",
    "lts-arm64",
    "lts-hwe-amd64",
    "lts-hwe-arm64",
    "lts-testing-amd64",
    "lts-testing-arm64",
    "lts-hwe-testing-amd64",
    "lts-hwe-testing-arm64",
    "lts-testing-50-amd64",
    "lts-testing-50-arm64",
    "lts-hwe-testing-50-amd64",
    "lts-hwe-testing-50-arm64",
    "lts-hwe-20260810",
    "lts-testing-44.20260810",
    "testing",
    "beta",
    "stable-44.20260810",  # promotion build: <stream>-<fedora>.<YYYYMMDD>
    "latest-43.20260810",
    "testing-44.20260810",  # dated build named in issue #829
    "stable-20260810",  # <stream>-<YYYYMMDD>
    "44.20260810",  # bare dated build
    "42",  # Fedora-version alias
    "42-43.20260810",
    "42-20260810",
    "0123456789abcdef0123456789abcdef01234567",  # full commit SHA tag: Dakota promote/rollback target
)

# Tags the backlog cleanup exists to remove.
DELETABLE_TAG_SAMPLES = (
    "lts-hwe-preview",
    "stream10-testing-old",
    "pr-123-10-hwe",
    "pr-123-lts-testing-amd64",
    "lts-testing-amd64-old",
    "abc1234",  # short commit tag from generate-tags; only full SHAs are rollback targets
    "abc1234-latest-44.20260810",  # commit tag from generate-tags
    "pr-123-testing-44.20260810",  # PR image tag
    "sha256-0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0.sig",
    "sha256:0f1e2d3c4b5a69788796a5b4c3d2e1f00f1e2d3c4b5a69788796a5b4c3d2e1f0",
)

QUANTIFIED_GROUP_PATTERN = re.compile(r"\)[?*+]")


def load_workflow() -> dict[str, Any]:
    """Load the org-wide cleanup workflow."""
    assert WORKFLOW_PATH.is_file(), f"Workflow not found: {WORKFLOW_PATH}"
    return yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))


def cleanup_job(workflow: dict[str, Any]) -> dict[str, Any]:
    return workflow.get("jobs", {}).get("cleanup", {})


def cleanup_steps(workflow: dict[str, Any]) -> list[dict[str, Any]]:
    steps = cleanup_job(workflow).get("steps", [])
    action_steps = [
        s for s in steps if s.get("uses", "").endswith("bootc-build/ghcr-cleanup")
    ]
    assert action_steps, "Workflow must contain at least one cleanup step"
    return action_steps


def keep_tags_pattern(workflow: dict[str, Any]) -> str:
    pattern = cleanup_job(workflow).get("env", {}).get("GHCR_CLEANUP_KEEP_TAGS")
    assert isinstance(pattern, str) and pattern.strip(), (
        "cleanup job must define GHCR_CLEANUP_KEEP_TAGS"
    )
    return pattern


def assert_no_quantified_group(pattern: str) -> None:
    """safe-regex2 rejects any quantified group; keep groups unquantified."""
    if QUANTIFIED_GROUP_PATTERN.search(pattern):
        raise ValueError(
            f"exclude-tags regex quantifies a group, which safe-regex2 rejects: {pattern}"
        )


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    return load_action_manifest()


@pytest.fixture(scope="module")
def cleanup_step(manifest: dict[str, Any]) -> dict[str, Any]:
    return get_cleanup_step(manifest)


class TestGhcrCleanupActionManifest:
    """Tests for bootc-build/ghcr-cleanup/action.yml."""

    def test_composite_action_structure(self, manifest: dict[str, Any]):
        assert manifest.get("name") == "bootc-build/ghcr-cleanup"
        assert manifest.get("runs", {}).get("using") == "composite"
        assert len(manifest.get("runs", {}).get("steps", [])) >= 1

    def test_third_party_action_is_pinned_to_full_sha(self, cleanup_step: dict[str, Any]):
        uses = cleanup_step.get("uses", "")
        validate_uses_ref(uses)

    def test_required_inputs_are_declared(self, manifest: dict[str, Any]):
        inputs = manifest.get("inputs", {})
        assert inputs.get("packages", {}).get("required") is True
        assert inputs.get("github-token", {}).get("required") is True

    def test_retention_defaults_are_safe(self, manifest: dict[str, Any]):
        inputs = manifest.get("inputs", {})
        validate_retention_defaults(inputs)

    def test_every_declared_input_is_forwarded(
        self, manifest: dict[str, Any], cleanup_step: dict[str, Any]
    ):
        inputs = manifest.get("inputs", {})
        step_with = cleanup_step.get("with", {})
        validate_input_forwarding(inputs, step_with)


class TestValidationGuards:
    """Negative unit tests to ensure validation logic catches dangerous regressions."""

    def test_rejects_mutable_tag(self):
        with pytest.raises(ValueError, match="pinned to a full 40-char SHA"):
            validate_uses_ref("dataaxiom/ghcr-cleanup-action@v1")

    def test_rejects_short_sha(self):
        with pytest.raises(ValueError, match="pinned to a full 40-char SHA"):
            validate_uses_ref("dataaxiom/ghcr-cleanup-action@d52806a")

    def test_rejects_zero_keep_n_tagged(self):
        inputs = {
            "keep-n-tagged": {"default": "0"},
            "keep-n-untagged": {"default": "7"},
            "older-than": {"default": "90 days"},
        }
        with pytest.raises(ValueError, match="must be >= 1"):
            validate_retention_defaults(inputs)

    def test_rejects_negative_keep_n_untagged(self):
        inputs = {
            "keep-n-tagged": {"default": "7"},
            "keep-n-untagged": {"default": "-1"},
            "older-than": {"default": "90 days"},
        }
        with pytest.raises(ValueError, match="must be >= 1"):
            validate_retention_defaults(inputs)

    def test_rejects_non_integer_retention_default(self):
        inputs = {
            "keep-n-tagged": {"default": "seven"},
            "keep-n-untagged": {"default": "7"},
            "older-than": {"default": "90 days"},
        }
        with pytest.raises(ValueError, match="must parse as an integer"):
            validate_retention_defaults(inputs)

    def test_rejects_empty_older_than(self):
        inputs = {
            "keep-n-tagged": {"default": "7"},
            "keep-n-untagged": {"default": "7"},
            "older-than": {"default": "   "},
        }
        with pytest.raises(ValueError, match="must not be empty"):
            validate_retention_defaults(inputs)

    def test_rejects_unforwarded_input(self):
        inputs = {
            "packages": {},
            "unforwarded-param": {},
        }
        step_with = {
            "packages": "${{ inputs.packages }}",
        }
        with pytest.raises(ValueError, match="Declared input 'unforwarded-param' is not forwarded"):
            validate_input_forwarding(inputs, step_with)


class TestGhcrCleanupWorkflow:
    """Guards for .github/workflows/ghcr-cleanup.yml schedule and invocation safety."""

    def test_workflow_callers_provide_required_inputs(self):
        workflow = yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))
        cleanup_job = workflow.get("jobs", {}).get("cleanup", {})
        steps = cleanup_job.get("steps", [])
        action_steps = [s for s in steps if s.get("uses", "").endswith("bootc-build/ghcr-cleanup")]
        assert len(action_steps) >= 1, "Workflow must contain at least one cleanup step"

        for step in action_steps:
            step_with = step.get("with", {})
            assert "packages" in step_with and step_with["packages"].strip()
            assert "github-token" in step_with and step_with["github-token"].strip()

            if "keep-n-tagged" in step_with:
                assert int(step_with["keep-n-tagged"]) >= 1
            if "keep-n-untagged" in step_with:
                assert int(step_with["keep-n-untagged"]) >= 1
            if "older-than" in step_with:
                assert str(step_with["older-than"]).strip()


class TestGhcrCleanupRetention:
    """Guards for release-tag retention and the dry-run preview gate."""

    def test_composite_declares_retention_inputs(self, manifest: dict[str, Any]):
        inputs = manifest.get("inputs", {})
        for name in ("exclude-tags", "use-regex", "dry-run"):
            assert name in inputs, f"Declared inputs must include '{name}'"

    def test_keep_tags_regex_protects_release_tags(self):
        regex = re.compile(keep_tags_pattern(load_workflow()))
        unprotected = [
            tag for tag in PROTECTED_TAG_SAMPLES if not regex.fullmatch(tag)
        ]
        assert not unprotected, (
            f"cleanup would delete protected release tags: {unprotected}"
        )

    def test_keep_tags_regex_leaves_backlog_deletable(self):
        regex = re.compile(keep_tags_pattern(load_workflow()))
        protected = [tag for tag in DELETABLE_TAG_SAMPLES if regex.fullmatch(tag)]
        assert not protected, (
            f"cleanup would never delete these backlog tags: {protected}"
        )

    def test_keep_tags_regex_protects_full_commit_sha(self):
        regex = re.compile(keep_tags_pattern(load_workflow()))
        sha = "0123456789abcdef0123456789abcdef01234567"
        assert len(sha) == 40
        assert regex.fullmatch(sha), (
            "Dakota promotes and rolls back by full commit SHA, so a 40-char SHA tag must be protected"
        )
        assert not regex.fullmatch(sha[:-1]), "only full 40-char SHAs are rollback targets"
        assert not regex.fullmatch(sha + "0"), "only full 40-char SHAs are rollback targets"

    def test_keep_tags_regex_is_safe_regex_compatible(self):
        assert_no_quantified_group(keep_tags_pattern(load_workflow()))

    def test_guard_rejects_quantified_group(self):
        with pytest.raises(ValueError, match="quantifies a group"):
            assert_no_quantified_group("^(stable-[0-9]+)?$")

    def test_cleanup_steps_apply_keep_tags_and_preview(self):
        workflow = load_workflow()
        for step in cleanup_steps(workflow):
            step_with = step.get("with", {})
            assert step_with.get("use-regex") is True, (
                "exclude-tags must be read as one regular expression"
            )
            assert (
                step_with.get("exclude-tags") == "${{ env.GHCR_CLEANUP_KEEP_TAGS }}"
            )
            assert step_with.get("dry-run") == "${{ env.GHCR_CLEANUP_DRY_RUN }}"

    def test_scheduled_runs_preview_by_default(self):
        workflow = load_workflow()
        triggers = workflow.get("on") or workflow.get(True)
        assert triggers is not None, "workflow must keep its triggers"
        assert triggers.get("schedule"), "weekly schedule must stay enabled"

        dispatch = triggers.get("workflow_dispatch", {})
        dry_run = dispatch.get("inputs", {}).get("dry-run", {})
        assert dry_run.get("type") == "choice"
        assert dry_run.get("options") == ["true", "false"]
        assert dry_run.get("default") == "true"

        expression = cleanup_job(workflow).get("env", {}).get("GHCR_CLEANUP_DRY_RUN")
        assert expression == "${{ inputs.dry-run || 'true' }}", (
            "scheduled runs carry no inputs, so the expression must fall back to preview"
        )
