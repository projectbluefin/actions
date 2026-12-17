#!/usr/bin/env bats
# Tests for the release-only workflow exemption in consumer-validation.yml.
#
# A workflow that creates or promotes a release has no non-publishing path:
# any consumer run would publish a release. The check therefore accepts
# "N/A — <reason>" on Consumer PR / Consumer CI run, but only when every
# consumer-facing file in the diff is a release-only workflow, and never for
# a bare N/A or a placeholder reason.
#
# The step's `run:` block is lifted out of the workflow and executed with a
# stub `gh` on PATH. Nothing here touches the network.
#
# Covers:
#   - a release-only diff accepts a reasoned N/A
#   - a non-release workflow still requires real URLs
#   - a release-only file plus any other action file still requires URLs
#   - bare N/A and TODO/TBD reasons are rejected
#   - real URLs keep passing, for release-only and other diffs
#   - bot and docs-only PRs still skip before the evidence rules

REPO_ROOT="$(cd "${BATS_TEST_DIRNAME}/../.." && pwd)"
WORKFLOW="${REPO_ROOT}/.github/workflows/consumer-validation.yml"

RELEASE_ONLY_FILE=".github/workflows/reusable-release.yml"
OTHER_WORKFLOW_FILE=".github/workflows/reusable-build.yml"
ACTION_FILE="bootc-build/push-image/action.yml"

VALID_URLS_BODY="$(cat <<'EOF'
## Consumer validation

Consumer PR: https://github.com/projectbluefin/dakota/pull/42
Consumer CI run: https://github.com/projectbluefin/dakota/actions/runs/4891234567
Out-of-org consumer impact: N/A — aurora/bazzite do not call this workflow.
EOF
)"

RELEASE_ONLY_NA_BODY="$(cat <<'EOF'
## Consumer validation

Consumer PR: N/A — release-only workflow: its only caller runs it from a workflow_dispatch release pipeline, and every run publishes a release.
Consumer CI run: N/A — the next dakota release run verifies the change after merge; tracked in #838.
Out-of-org consumer impact: N/A — aurora/bazzite do not call this workflow.
EOF
)"

# Lift the check step's `run: |` block out of the workflow and dedent it so
# the tests execute the script the workflow executes, not a drifting copy.
extract_run_block() {
	awk '
		!looking && /- name: Require consumer validation evidence/ { looking = 1; next }
		looking && !grab && /^[ ]*run: *\|/ {
			grab = 1
			match($0, /^[ ]*/)
			base = RLENGTH
			next
		}
		grab {
			if ($0 ~ /^[ ]*$/) { print ""; next }
			match($0, /^[ ]*/)
			cur = RLENGTH
			if (cur <= base) { exit }
			if (dedent == 0) { dedent = cur }
			print substr($0, dedent + 1)
		}
	' "${WORKFLOW}"
}

make_gh_stub() {
	local dir="$1"
	cat >"${dir}/gh" <<'EOF'
#!/bin/bash
case "${1}" in
  pr)
    case "${2}" in
      view)
        if printf '%s\n' "$*" | grep -q -- '--json author'; then
          printf '%s\n' "${STUB_AUTHOR}"
        else
          cat "${STUB_BODY_FILE}"
        fi
        ;;
      diff)
        printf '%s\n' "${STUB_FILES}"
        ;;
    esac
    ;;
esac
EOF
	chmod +x "${dir}/gh"
}

setup() {
	TMP_DIR="$(mktemp -d)"
	mkdir -p "${TMP_DIR}/bin"
	make_gh_stub "${TMP_DIR}/bin"
	extract_run_block >"${TMP_DIR}/check.sh"
}

teardown() {
	rm -rf "${TMP_DIR}"
}

write_body() {
	cat >"${TMP_DIR}/body.md"
}

run_check() {
	local author="$1"
	local files="$2"
	run env \
		PATH="${TMP_DIR}/bin:${PATH}" \
		STUB_AUTHOR="${author}" \
		STUB_FILES="${files}" \
		STUB_BODY_FILE="${TMP_DIR}/body.md" \
		GH_TOKEN=test-token \
		PR_NUMBER=839 \
		GH_REPO=projectbluefin/actions \
		bash "${TMP_DIR}/check.sh"
}

@test "extracted script is the real check step" {
	grep -q 'set -euo pipefail' "${TMP_DIR}/check.sh"
	grep -q 'is_release_only_workflow' "${TMP_DIR}/check.sh"
	! grep -q -- '- name: Require consumer validation evidence' "${TMP_DIR}/check.sh"
}

@test "release-only diff accepts a reasoned N/A" {
	write_body <<'EOF'
Consumer PR: N/A — release-only workflow: no non-publishing path exists.
Consumer CI run: N/A — the next dakota release run verifies it after merge.
Out-of-org consumer impact: N/A — aurora/bazzite do not call it.
EOF
	run_check "dtg01100" "${RELEASE_ONLY_FILE}"
	[ "${status}" -eq 0 ]
	[[ "${output}" == *"Consumer validation evidence found."* ]]
}

@test "a release workflow outside the allowlist still requires real URLs" {
	write_body <<'EOF'
Consumer PR: N/A — release-only workflow: no non-publishing path exists.
Consumer CI run: N/A — the next release run verifies it after merge.
Out-of-org consumer impact: N/A — out-of-org images do not call it.
EOF
	run_check "dtg01100" "${RELEASE_ONLY_FILE}
.github/workflows/reusable-execute-release.yml"
	[ "${status}" -eq 1 ]
	[[ "${output}" == *"Consumer PR must contain"* ]]
}

@test "a non-release workflow still requires real URLs" {
	write_body <<'EOF'
Consumer PR: N/A — release-only workflow: no non-publishing path exists.
Consumer CI run: N/A — the next release run verifies it after merge.
Out-of-org consumer impact: N/A — out-of-org images do not call it.
EOF
	run_check "dtg01100" "${OTHER_WORKFLOW_FILE}"
	[ "${status}" -eq 1 ]
	[[ "${output}" == *"Consumer PR must contain"* ]]
}

@test "release-only plus another action file still requires real URLs" {
	write_body <<'EOF'
Consumer PR: N/A — release-only workflow: no non-publishing path exists.
Consumer CI run: N/A — the next release run verifies it after merge.
Out-of-org consumer impact: N/A — out-of-org images do not call it.
EOF
	run_check "dtg01100" "${RELEASE_ONLY_FILE}
${ACTION_FILE}"
	[ "${status}" -eq 1 ]
	[[ "${output}" == *"Consumer PR must contain"* ]]
}

@test "a bare N/A is rejected" {
	write_body <<'EOF'
Consumer PR: N/A
Consumer CI run: N/A
Out-of-org consumer impact: N/A — out-of-org images do not call it.
EOF
	run_check "dtg01100" "${RELEASE_ONLY_FILE}"
	[ "${status}" -eq 1 ]
}

@test "a TODO reason is rejected" {
	write_body <<'EOF'
Consumer PR: N/A — TODO follow up later.
Consumer CI run: N/A — the next release run verifies it.
Out-of-org consumer impact: N/A — out-of-org images do not call it.
EOF
	run_check "dtg01100" "${RELEASE_ONLY_FILE}"
	[ "${status}" -eq 1 ]
	[[ "${output}" == *"N/A reason must explain"* ]]
}

@test "real URLs still pass on a release-only diff" {
	printf '%s\n' "${VALID_URLS_BODY}" | write_body
	run_check "dtg01100" "${RELEASE_ONLY_FILE}"
	[ "${status}" -eq 0 ]
}

@test "real URLs still pass on a non-release diff" {
	printf '%s\n' "${VALID_URLS_BODY}" | write_body
	run_check "dtg01100" "${OTHER_WORKFLOW_FILE}"
	[ "${status}" -eq 0 ]
}

@test "bot PRs skip before the evidence rules" {
	write_body <<'EOF'
Consumer PR: N/A
Consumer CI run: N/A
Out-of-org consumer impact: N/A
EOF
	run_check "renovate[bot]" "${OTHER_WORKFLOW_FILE}"
	[ "${status}" -eq 0 ]
	[[ "${output}" == *"Bot PR detected"* ]]
}

@test "docs-only PRs skip before the evidence rules" {
	printf '%s\n' "${RELEASE_ONLY_NA_BODY}" | write_body
	run_check "dtg01100" "docs/skills/consumer-validation.md"
	[ "${status}" -eq 0 ]
	[[ "${output}" == *"No consumer-facing action changes detected"* ]]
}
