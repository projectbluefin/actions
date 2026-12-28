#!/usr/bin/env bats
# Tests for the push-image action's push-with-retry shell step.
#
# The shell logic lives inline in bootc-build/push-image/action.yml.
# PUSH_LOGIC is a verbatim copy of the step, so any edit to the action must also
# update this file; tests/test_inline_step_copies_sync.py fails until it does.
#
# Covers:
#   - Registry path lowercasing
#   - Default tag selection (first tag when DEFAULT_TAG_INPUT is empty)
#   - Explicit default tag when DEFAULT_TAG_INPUT is set
#   - Empty TAGS → error exit
#   - Successful push → digest written to GITHUB_OUTPUT
#   - Digest taken from buildah --digestfile, never from the mutable tag
#   - Retry: digest file empty first attempt, valid on second
#   - Retry: buildah exits nonzero first attempt, succeeds on second
#   - Exhausted retries (MAX_ATTEMPTS=1, push always fails) → exit 1
#   - Alias tags: skopeo copy called for non-default tags
#   - Single tag: no skopeo copy call
#   - FORCE_COMPRESSION=true adds --force-compression flag
#   - FORCE_COMPRESSION=false omits --force-compression flag
#   - registry-path written to GITHUB_OUTPUT (lowercased)

# ── Shared push logic (verbatim from action.yml push step) ───────────────────

PUSH_LOGIC=$(cat <<'SNIPPET_EOF'
set -euo pipefail

REGISTRY_LOWER="${REGISTRY,,}/${GITHUB_REPOSITORY_OWNER,,}"
echo "registry-path=${REGISTRY_LOWER}" >> "$GITHUB_OUTPUT"

# Determine default tag (first tag if not specified)
read -r -a TAG_ARRAY <<< "${TAGS}"
if [[ ${#TAG_ARRAY[@]} -eq 0 ]]; then
  echo "::error::At least one tag must be provided"
  exit 1
fi
DEFAULT_TAG="${DEFAULT_TAG_INPUT:-${TAG_ARRAY[0]}}"

FC_FLAG=""
if [[ "${FORCE_COMPRESSION}" == "true" ]]; then
  FC_FLAG="--force-compression"
fi

attempt=0
while true; do
  attempt=$((attempt + 1))
  rm -f "${DIGEST_FILE}"

  # sudo required: build-ghcr runs as root, so the image is in root's
  # container storage (/var/lib/containers/storage).  Rootless buildah
  # cannot see root's storage; sudo makes it visible.
  # --authfile uses the same explicit path as sudo podman login above,
  # bypassing XDG_RUNTIME_DIR which is inaccessible to sudo on Ubuntu 24.04.
  # --retry-delay requires buildah >= 1.28 (ubuntu-24.04 ships 1.35+)
  # Test the push itself: under `set -e` a bare failing push would end the
  # step here and the retry below would never run.
  if sudo buildah push \
    --authfile "${RUNNER_TEMP}/push-auth.json" \
    --compression-format "${COMPRESSION_FORMAT}" \
    --compression-level 3 \
    ${FC_FLAG:+${FC_FLAG}} \
    --retry 5 --retry-delay 30s \
    --digestfile "${DIGEST_FILE}" \
    "${IMAGE_NAME}:${DEFAULT_TAG}" \
    "${REGISTRY_LOWER}/${IMAGE_NAME}:${DEFAULT_TAG}"; then
    # The digest comes from the push itself, never from reading the
    # mutable tag back: a stale registry read would return the
    # digest of the previous image and the wrong image would be signed.
    # buildah ran as root, so hand the digest file to the runner user.
    sudo chown "$(id -u):$(id -g)" "${DIGEST_FILE}"

    if [[ -s "${DIGEST_FILE}" ]] && [[ $(<"${DIGEST_FILE}") == sha256:* ]]; then
      break
    fi
  fi

  if [[ ${attempt} -ge ${MAX_ATTEMPTS} ]]; then
    echo "::error::Push failed after ${MAX_ATTEMPTS} attempts"
    exit 1
  fi
  echo "Push attempt ${attempt} failed, retrying in ${RETRY_WAIT}s..."
  sleep "${RETRY_WAIT}"
done

DIGEST=$(<"${DIGEST_FILE}")
echo "digest=${DIGEST}" >> "$GITHUB_OUTPUT"

# Server-side copy for all alias tags (no re-upload)
for tag in "${TAG_ARRAY[@]}"; do
  if [[ "${tag}" != "${DEFAULT_TAG}" ]]; then
    skopeo copy \
      "docker://${REGISTRY_LOWER}/${IMAGE_NAME}@${DIGEST}" \
      "docker://${REGISTRY_LOWER}/${IMAGE_NAME}:${tag}"
  fi
done
SNIPPET_EOF
)

# Mock buildah that records its args (when BUILDAH_CALL_LOG is set) and writes
# PUSHED_DIGEST to the --digestfile path.
write_buildah_mock() {
  cat > "${MOCK_DIR}/buildah" << 'EOF'
#!/usr/bin/env bash
[[ -n "${BUILDAH_CALL_LOG:-}" ]] && echo "$@" >> "${BUILDAH_CALL_LOG}"
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "--digestfile" ]]; then printf '%s' "${PUSHED_DIGEST:-}" > "$2"; fi
  shift
done
exit 0
EOF
  chmod +x "${MOCK_DIR}/buildah"
}

setup() {
  TEST_TMP=$(mktemp -d)
  export GITHUB_OUTPUT="${TEST_TMP}/github_output"
  touch "$GITHUB_OUTPUT"

  export MOCK_DIR="${TEST_TMP}/bin"
  mkdir -p "$MOCK_DIR"
  export PATH="${MOCK_DIR}:${PATH}"

  # Mock sudo: pass-through (no privilege needed in tests)
  cat > "${MOCK_DIR}/sudo" << 'EOF'
#!/usr/bin/env bash
"$@"
EOF
  chmod +x "${MOCK_DIR}/sudo"

  # Mock sleep: no-op (don't actually wait between retries)
  cat > "${MOCK_DIR}/sleep" << 'EOF'
#!/usr/bin/env bash
exit 0
EOF
  chmod +x "${MOCK_DIR}/sleep"

  # Default mock buildah: success; writes PUSHED_DIGEST to --digestfile like
  # the real push does (an empty PUSHED_DIGEST leaves the file empty).
  export PUSHED_DIGEST="sha256:abc123def456deadbeef"
  write_buildah_mock

  # Default mock skopeo: returns valid digest JSON for inspect; no-op for copy
  cat > "${MOCK_DIR}/skopeo" << 'EOF'
#!/usr/bin/env bash
if [[ "$1" == "inspect" ]]; then
  echo '{"Digest":"sha256:abc123def456deadbeef"}'
fi
exit 0
EOF
  chmod +x "${MOCK_DIR}/skopeo"

  # Record buildah and skopeo invocations for assertion
  export BUILDAH_CALL_LOG="${TEST_TMP}/buildah_calls"
  export SKOPEO_CALL_LOG="${TEST_TMP}/skopeo_calls"
  touch "$BUILDAH_CALL_LOG" "$SKOPEO_CALL_LOG"

  # Default env vars
  export IMAGE_NAME="my-image"
  export TAGS="testing"
  export DEFAULT_TAG_INPUT=""
  export REGISTRY="ghcr.io"
  export GITHUB_REPOSITORY_OWNER="ProjectBluefin"
  export MAX_ATTEMPTS="3"
  export RETRY_WAIT="1"
  export COMPRESSION_FORMAT="zstd:chunked"
  export FORCE_COMPRESSION="false"
  export RUNNER_TEMP="${TEST_TMP}"
  export DIGEST_FILE="${TEST_TMP}/push-digest"
}

teardown() {
  rm -rf "$TEST_TMP"
}

get_output() {
  grep "^$1=" "$GITHUB_OUTPUT" | tail -1 | cut -d= -f2-
}

run_push() {
  run bash -c "$PUSH_LOGIC"
}

# ── Registry path ─────────────────────────────────────────────────────────────

@test "registry path is lowercased and written to GITHUB_OUTPUT" {
  export REGISTRY="GHCR.IO"
  export GITHUB_REPOSITORY_OWNER="ProjectBluefin"
  run_push
  [ "$status" -eq 0 ]
  [ "$(get_output registry-path)" = "ghcr.io/projectbluefin" ]
}

@test "registry path already lowercase stays correct" {
  export REGISTRY="ghcr.io"
  export GITHUB_REPOSITORY_OWNER="projectbluefin"
  run_push
  [ "$status" -eq 0 ]
  [ "$(get_output registry-path)" = "ghcr.io/projectbluefin" ]
}

# ── Default tag selection ─────────────────────────────────────────────────────

@test "default tag uses first tag when DEFAULT_TAG_INPUT is empty" {
  export TAGS="testing stable"
  export DEFAULT_TAG_INPUT=""

  # Capture which tag buildah was called with
  write_buildah_mock

  run_push
  [ "$status" -eq 0 ]
  grep -q "my-image:testing" "$BUILDAH_CALL_LOG"
}

@test "explicit DEFAULT_TAG_INPUT overrides first tag" {
  export TAGS="testing stable"
  export DEFAULT_TAG_INPUT="stable"

  write_buildah_mock

  run_push
  [ "$status" -eq 0 ]
  grep -q "my-image:stable" "$BUILDAH_CALL_LOG"
}

@test "empty TAGS exits with error" {
  export TAGS=""
  run_push
  [ "$status" -ne 0 ]
  [[ "$output" == *"At least one tag must be provided"* ]]
}

# ── Successful push ───────────────────────────────────────────────────────────

@test "successful push writes digest to GITHUB_OUTPUT" {
  run_push
  [ "$status" -eq 0 ]
  [ "$(get_output digest)" = "sha256:abc123def456deadbeef" ]
}

@test "buildah push called with --authfile argument" {
  write_buildah_mock

  run_push
  [ "$status" -eq 0 ]
  grep -q -- "--authfile" "$BUILDAH_CALL_LOG"
}

@test "buildah push called with correct registry path" {
  export GITHUB_REPOSITORY_OWNER="projectbluefin"
  write_buildah_mock

  run_push
  [ "$status" -eq 0 ]
  grep -q "ghcr.io/projectbluefin/my-image:testing" "$BUILDAH_CALL_LOG"
}

# ── Retry logic ───────────────────────────────────────────────────────────────

@test "push retries after buildah writes an empty digest file" {
  cat > "${MOCK_DIR}/buildah" << EOF
#!/usr/bin/env bash
COUNT_FILE="${TEST_TMP}/buildah_count"
n=\$(cat "\$COUNT_FILE" 2>/dev/null || echo 0)
n=\$((n + 1))
echo "\$n" > "\$COUNT_FILE"
while [[ \$# -gt 0 ]]; do
  if [[ "\$1" == "--digestfile" ]]; then
    if [[ \$n -lt 2 ]]; then : > "\$2"; else printf 'sha256:retried-ok' > "\$2"; fi
  fi
  shift
done
exit 0
EOF
  chmod +x "${MOCK_DIR}/buildah"

  run_push
  [ "$status" -eq 0 ]
  [ "$(get_output digest)" = "sha256:retried-ok" ]
}

@test "push fails after MAX_ATTEMPTS exhausted when digest file stays empty" {
  export MAX_ATTEMPTS="2"
  export PUSHED_DIGEST=""
  write_buildah_mock

  run_push
  [ "$status" -ne 0 ]
  [[ "$output" == *"Push failed after"* ]]
}

@test "digest comes from the push, not from a stale registry read of the tag" {
  export TAGS="testing stable"
  export PUSHED_DIGEST="sha256:newpushed"
  write_buildah_mock
  # Registry still reports the previous image for the tag.
  cat > "${MOCK_DIR}/skopeo" << EOF
#!/usr/bin/env bash
echo "\$@" >> "${SKOPEO_CALL_LOG}"
if [[ "\$1" == "inspect" ]]; then
  echo '{"Digest":"sha256:oldstale"}'
fi
exit 0
EOF
  chmod +x "${MOCK_DIR}/skopeo"

  run_push
  [ "$status" -eq 0 ]
  [ "$(get_output digest)" = "sha256:newpushed" ]
  run grep -q '^inspect' "$SKOPEO_CALL_LOG"
  [ "$status" -eq 1 ]
  grep -q 'copy docker://ghcr.io/projectbluefin/my-image@sha256:newpushed docker://ghcr.io/projectbluefin/my-image:stable' "$SKOPEO_CALL_LOG"
  ! grep -q 'oldstale' "$SKOPEO_CALL_LOG"
}

@test "push retries after buildah exits nonzero" {
  cat > "${MOCK_DIR}/buildah" << EOF
#!/usr/bin/env bash
COUNT_FILE="${TEST_TMP}/buildah_count"
n=\$(cat "\$COUNT_FILE" 2>/dev/null || echo 0)
n=\$((n + 1))
echo "\$n" > "\$COUNT_FILE"
[[ \$n -lt 2 ]] && exit 125
while [[ \$# -gt 0 ]]; do
  if [[ "\$1" == "--digestfile" ]]; then printf 'sha256:retried-ok' > "\$2"; fi
  shift
done
exit 0
EOF
  chmod +x "${MOCK_DIR}/buildah"

  run_push
  [ "$status" -eq 0 ]
  [ "$(cat "${TEST_TMP}/buildah_count")" -eq 2 ]
  [ "$(get_output digest)" = "sha256:retried-ok" ]
}

@test "a failed push never counts as success even if it wrote a digest" {
  export MAX_ATTEMPTS="2"
  cat > "${MOCK_DIR}/buildah" << 'EOF'
#!/usr/bin/env bash
echo "$@" >> "${BUILDAH_CALL_LOG}"
while [[ $# -gt 0 ]]; do
  if [[ "$1" == "--digestfile" ]]; then printf 'sha256:not-pushed' > "$2"; fi
  shift
done
exit 125
EOF
  chmod +x "${MOCK_DIR}/buildah"

  run_push
  [ "$status" -ne 0 ]
  [ "$(wc -l < "$BUILDAH_CALL_LOG")" -eq 2 ]
  [[ "$output" == *"Push failed after 2 attempts"* ]]
  [ -z "$(get_output digest)" ]
}

@test "push fails immediately when buildah exits nonzero and MAX_ATTEMPTS=1" {
  export MAX_ATTEMPTS="1"
  cat > "${MOCK_DIR}/buildah" << 'EOF'
#!/usr/bin/env bash
exit 1
EOF
  chmod +x "${MOCK_DIR}/buildah"

  run_push
  [ "$status" -ne 0 ]
}

# ── Alias tag copy ────────────────────────────────────────────────────────────

@test "no skopeo copy when single tag" {
  export TAGS="testing"
  cat > "${MOCK_DIR}/skopeo" << EOF
#!/usr/bin/env bash
if [[ "\$1" == "inspect" ]]; then
  echo '{"Digest":"sha256:abc"}'
fi
echo "\$@" >> "${SKOPEO_CALL_LOG}"
exit 0
EOF
  chmod +x "${MOCK_DIR}/skopeo"

  run_push
  [ "$status" -eq 0 ]
  # Only the inspect call should appear; no 'copy' call
  run grep -q '^copy ' "$SKOPEO_CALL_LOG"
  [ "$status" -eq 1 ]
}

@test "skopeo copy called for each non-default alias tag" {
  export TAGS="testing stable latest"
  export DEFAULT_TAG_INPUT="testing"

  cat > "${MOCK_DIR}/skopeo" << EOF
#!/usr/bin/env bash
if [[ "\$1" == "inspect" ]]; then
  echo '{"Digest":"sha256:abc"}'
fi
echo "\$@" >> "${SKOPEO_CALL_LOG}"
exit 0
EOF
  chmod +x "${MOCK_DIR}/skopeo"

  run_push
  [ "$status" -eq 0 ]
  grep -q "copy.*:stable" "$SKOPEO_CALL_LOG"
  grep -q "copy.*:latest" "$SKOPEO_CALL_LOG"
}

@test "skopeo copy not called for the default tag itself" {
  export TAGS="testing stable"
  export DEFAULT_TAG_INPUT="testing"

  cat > "${MOCK_DIR}/skopeo" << EOF
#!/usr/bin/env bash
if [[ "\$1" == "inspect" ]]; then
  echo '{"Digest":"sha256:abc"}'
fi
echo "\$@" >> "${SKOPEO_CALL_LOG}"
exit 0
EOF
  chmod +x "${MOCK_DIR}/skopeo"

  run_push
  [ "$status" -eq 0 ]
  # 'copy' should not target the default tag
  grep -q 'copy .*:stable$' "$SKOPEO_CALL_LOG"
  run grep -qE '^copy .* docker://[^ ]+:testing$' "$SKOPEO_CALL_LOG"
  [ "$status" -eq 1 ]
}

# ── force-compression flag ────────────────────────────────────────────────────

@test "FORCE_COMPRESSION=true passes --force-compression to buildah" {
  export FORCE_COMPRESSION="true"
  write_buildah_mock

  run_push
  [ "$status" -eq 0 ]
  grep -q -- "--force-compression" "$BUILDAH_CALL_LOG"
}

@test "FORCE_COMPRESSION=false omits --force-compression from buildah" {
  export FORCE_COMPRESSION="false"
  write_buildah_mock

  run_push
  [ "$status" -eq 0 ]
  ! grep -q -- "--force-compression" "$BUILDAH_CALL_LOG"
}
