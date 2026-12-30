#!/usr/bin/env bats
# Tests for the `sbom_digest_binding` input in reusable-release.yml (artifact mode).
#
# The failure this guards against: image A is promoted and released, then a
# later image B builds successfully. "Newest successful build" picks B, so B's
# package inventory is published on A's release — or, when the artifact cannot
# be downloaded, an empty SPDX placeholder is published.
#
# The "Find latest successful build run" step's `run:` block is lifted out of
# the workflow and executed for real, with stub `gh` and `skopeo` on PATH.
# Nothing here touches the network.
#
# Covers:
#   - binding off selects the newest successful run that no pull request started
#   - binding on selects the run whose artifact carries the promoted digest,
#     and returns its commit even when a newer run exists
#   - binding on skips runs whose artifact is missing or carries another digest
#   - binding on fails before publication when no run matches
#   - binding on fails when the promoted digest cannot be resolved
#   - the workflow wires the input to the selection and the artifact download

REPO_ROOT="$(cd "${BATS_TEST_DIRNAME}/../.." && pwd)"
WORKFLOW="${REPO_ROOT}/.github/workflows/reusable-release.yml"

A_DIGEST="sha256:$(printf 'a%.0s' {1..64})"
B_DIGEST="sha256:$(printf 'b%.0s' {1..64})"

# Lift the selection step's `run: |` block out of the workflow and dedent it so
# the tests execute the script the workflow executes, not a drifting copy.
extract_run_block() {
	awk '
		!looking && /- name: Find latest successful build run/ { looking = 1; next }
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

# Stub `gh` simulating three successful runs: 300 (newest, a pull request run),
# 200 (newest build, image B) and 100 (older build, image A). The listing
# honours --limit and --jq so binding-off takes the same path as production.
# STUB_BEHAVIOR controls which artifacts and runs exist:
#   ok        — both artifacts download and each records its own digest
#   b-missing — run 200's artifact is gone; run 100 still has A
#   none      — no artifact can be downloaded
#   only-pr   — the pull request run is the only run listed
make_gh_stub() {
	local dir="$1"
	cat >"${dir}/gh" <<'EOF'
#!/bin/bash
echo "$*" >> "${STUB_LOG}"

if [[ "${1}" == "run" && "${2}" == "list" ]]; then
  limit=100
  jq_filter=""
  args=("$@")
  for ((i = 0; i < ${#args[@]}; i++)); do
    case "${args[$i]}" in
      --limit) limit="${args[$((i + 1))]}" ;;
      --jq) jq_filter="${args[$((i + 1))]}" ;;
    esac
  done
  runs='[{"databaseId":300,"headSha":"cccccccccccccccccccccccccccccccccccccccc","event":"pull_request"},{"databaseId":200,"headSha":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","event":"push"},{"databaseId":100,"headSha":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","event":"push"}]'
  if [[ "${STUB_BEHAVIOR}" == "only-pr" ]]; then
    runs="$(jq -c '.[:1]' <<<"${runs}")"
  fi
  jq -c --argjson limit "${limit}" '.[:$limit]' <<<"${runs}" | jq -c "${jq_filter:-.}"
  exit 0
fi

if [[ "${1}" == "run" && "${2}" == "download" ]]; then
  run_id="${3}"
  dir="${!#}"
  mkdir -p "${dir}"
  case "${STUB_BEHAVIOR}:${run_id}" in
    b-missing:200 | none:*)
      echo "artifact not found for run ${run_id}" >&2
      exit 2
      ;;
  esac
  if [[ "${run_id}" == "100" || "${run_id}" == "300" ]]; then
    printf '%s\n' "${STUB_A_DIGEST}" > "${dir}/image-digest"
  else
    printf '%s\n' "${STUB_B_DIGEST}" > "${dir}/image-digest"
  fi
  exit 0
fi

echo "unexpected gh call: $*" >&2
exit 2
EOF
	chmod +x "${dir}/gh"
}

# Stub `skopeo` reporting STUB_PROMOTED_DIGEST for the promoted tag.
make_skopeo_stub() {
	local dir="$1"
	cat >"${dir}/skopeo" <<'EOF'
#!/bin/bash
printf '%s\n' "${STUB_PROMOTED_DIGEST}"
EOF
	chmod +x "${dir}/skopeo"
}

setup() {
	[ -f "${WORKFLOW}" ]
	SCRIPT="${BATS_TEST_TMPDIR}/select-build-run.sh"
	extract_run_block >"${SCRIPT}"
	[ -s "${SCRIPT}" ]
	grep -q 'SBOM_DIGEST_BINDING' "${SCRIPT}"

	export GH_OUTPUT="${BATS_TEST_TMPDIR}/github_output"
	export STUB_LOG="${BATS_TEST_TMPDIR}/gh-calls.log"
	touch "${GH_OUTPUT}" "${STUB_LOG}"

	export MOCK_BIN="${BATS_TEST_TMPDIR}/bin"
	mkdir -p "${MOCK_BIN}"
	make_gh_stub "${MOCK_BIN}"
	make_skopeo_stub "${MOCK_BIN}"

	export STUB_A_DIGEST="${A_DIGEST}"
	export STUB_B_DIGEST="${B_DIGEST}"
	export STUB_PROMOTED_DIGEST="${A_DIGEST}"
	export STUB_BEHAVIOR="ok"

	export BUILD_WORKFLOW="build-image.yml"
	export BUILD_BRANCH="main"
	export REPOSITORY="projectbluefin/finpilot"
	export IMAGE="ghcr.io/projectbluefin/finpilot"
	export STREAM_NAME="stable"
	export SBOM_ARTIFACT="sbom-finpilot"
	export GH_TOKEN="test"
}

teardown() {
	rm -rf "${BATS_TEST_TMPDIR}"
}

# Run the extracted step with the stubs first on PATH.
run_selection() {
	run env \
		PATH="${MOCK_BIN}:${PATH}" \
		GITHUB_OUTPUT="${GH_OUTPUT}" \
		SBOM_DIGEST_BINDING="${1}" \
		bash "${SCRIPT}"
}

get_output() {
	sed -n "s/^$1=//p" "${GH_OUTPUT}" | tail -1
}

# ── static wiring ────────────────────────────────────────────────────────────

@test "input is opt-in with default false" {
	run bash -c "grep -A8 '^      sbom_digest_binding:' '${WORKFLOW}'"
	[ "$status" -eq 0 ]
	[[ "$output" == *"default: false"* ]]
	[[ "$output" == *"type: boolean"* ]]
}

@test "artifact download only tolerates failure when binding is off" {
	grep -Fq 'continue-on-error: ${{ !inputs.sbom_digest_binding }}' "${WORKFLOW}"
}

@test "binding path lists more than the newest run" {
	grep -Fq -- '--limit 100' "${WORKFLOW}"
}

# ── binding off: newest run, never one a pull request started ────────────────

@test "binding off selects the newest successful run" {
	run_selection "false"
	[ "$status" -eq 0 ]
	[ "$(get_output run_id)" = "200" ]
	[ "$(get_output sha)" = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb" ]
	[ -z "$(get_output digest)" ]
}

@test "binding off fails when only a pull request run succeeded" {
	export STUB_BEHAVIOR="only-pr"
	run_selection "false"
	[ "$status" -eq 1 ]
	[[ "$output" == *"Could not find a successful"* ]]
	[ -z "$(get_output run_id)" ]
}

# ── binding on: the SBOM follows the promoted digest ─────────────────────────

@test "binding on picks the older matching run over a newer non-matching run" {
	run_selection "true"
	[ "$status" -eq 0 ]
	[ "$(get_output run_id)" = "100" ]
	[ "$(get_output digest)" = "${A_DIGEST}" ]
	[ "$(get_output sha)" = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" ]
	grep -Fq -- "--json databaseId,headSha,event" "${STUB_LOG}"
}

@test "binding on skips a newer run whose artifact is missing" {
	export STUB_BEHAVIOR="b-missing"
	run_selection "true"
	[ "$status" -eq 0 ]
	[ "$(get_output run_id)" = "100" ]
	[ "$(get_output digest)" = "${A_DIGEST}" ]
	[ "$(get_output sha)" = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" ]
	grep -Fq -- "--json databaseId,headSha,event" "${STUB_LOG}"
}

@test "binding on fails before publication when no run matches" {
	export STUB_BEHAVIOR="none"
	run_selection "true"
	[ "$status" -eq 1 ]
	[[ "$output" == *"No retained SBOM matches digest ${A_DIGEST}"* ]]
	[ -z "$(get_output run_id)" ]
}

@test "binding on fails when the promoted digest cannot be resolved" {
	export STUB_PROMOTED_DIGEST="sha256:not-a-digest"
	run_selection "true"
	[ "$status" -eq 1 ]
	[[ "$output" == *"Could not resolve a valid digest"* ]]
	[ ! -s "${STUB_LOG}" ]
	[ -z "$(get_output run_id)" ]
}

@test "binding on fails when skopeo resolves nothing" {
	export STUB_PROMOTED_DIGEST=""
	run_selection "true"
	[ "$status" -eq 1 ]
	[[ "$output" == *"Could not resolve a valid digest"* ]]
	[ ! -s "${STUB_LOG}" ]
}
