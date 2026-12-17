#!/usr/bin/env bats
# Tests for actions/find-alert-issue/find_alert_issue.sh
#
# Regression coverage for projectbluefin/actions#812: an alert lookup matched
# issues by title alone, so a stranger who opened an issue with the same title
# could shadow the alert — the lookup then failed on two matches or adopted
# the stranger's issue.
#
# Covers:
#   - an issue created by the workflow bot is found
#   - a same-titled issue from another account is ignored, even when listed first
#   - when only a stranger created the title, no issue is reported (caller opens one)
#   - pull requests carrying the title are never issues
#   - two issues from the trusted account still refuse the lookup
#   - a dedicated bot author can be configured
#   - the title is matched exactly, not as a prefix or a regex
#   - an empty author is rejected instead of matching every account
#   - a newline in the title cannot start its own workflow command
#   - matching works across paginated responses
#   - the requested issue state reaches the API call
#   - a failed API call fails the step instead of reporting "no issue"
#   - a transient failure is retried and the alert is still found (#840)
#   - retries stop at the configured attempt count and the step still fails
#   - a newline in the author cannot start its own workflow command

setup() {
  SCRIPT="${BATS_TEST_DIRNAME}/../../actions/find-alert-issue/find_alert_issue.sh"
  TEST_TMP="$(mktemp -d)"
  export GITHUB_OUTPUT="${TEST_TMP}/github_output"
  touch "$GITHUB_OUTPUT"
  export MOCK_DIR="${TEST_TMP}/bin"
  mkdir -p "$MOCK_DIR"
  export PATH="${MOCK_DIR}:${PATH}"
  export PAGES_FILE="${TEST_TMP}/pages.json"

  export GH_TOKEN="test-token"
  export GH_REPO="projectbluefin/actions"
  export TITLE="[CI] Tests failed"
  export AUTHOR="github-actions[bot]"
  export STATE="all"
  export FIND_ALERT_ATTEMPTS=3
  export FIND_ALERT_RETRY_DELAY=0

  cat > "${MOCK_DIR}/gh" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${MOCK_DIR}/gh_calls"
cat "${PAGES_FILE}"
MOCK
  chmod +x "${MOCK_DIR}/gh"
}

teardown() {
  rm -rf "${TEST_TMP}"
}

# One REST issue object. Strings are JSON-encoded with jq so titles can carry
# brackets, quotes or newlines. A non-empty fourth argument marks the object as
# a PR, the way the issues endpoint does for pull requests.
json_string() {
  printf '%s' "$1" | jq -Rs .
}

issue_json() {
  local number="$1" title="$2" login="$3" pr_url="${4:-}"
  if [ -n "$pr_url" ]; then
    printf '{"number":%s,"title":%s,"user":{"login":%s},"pull_request":{"url":%s}}' \
      "$number" "$(json_string "$title")" "$(json_string "$login")" "$(json_string "$pr_url")"
  else
    printf '{"number":%s,"title":%s,"user":{"login":%s},"pull_request":null}' \
      "$number" "$(json_string "$title")" "$(json_string "$login")"
  fi
}

write_pages() {
  printf '%s' "$1" > "$PAGES_FILE"
}

output_issue_number() {
  sed -n 's/^issue_number=//p' "$GITHUB_OUTPUT"
}

@test "finds the issue created by the trusted author" {
  write_pages "[[$(issue_json 3 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  [ "$(output_issue_number)" = "3" ]
}

@test "ignores a same-titled issue from another account listed first" {
  write_pages "[[$(issue_json 9 "$TITLE" 'mallory'),
                 $(issue_json 3 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  [ "$(output_issue_number)" = "3" ]
  [[ "$output" == *"Found alert issue #3"* ]]
}

@test "reports no issue when only a stranger created the title" {
  write_pages "[[$(issue_json 9 "$TITLE" 'mallory')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  [ -z "$(output_issue_number)" ]
}

@test "never treats a pull request with the title as the alert issue" {
  write_pages "[[$(issue_json 4 "$TITLE" 'github-actions[bot]' \
    'https://github.com/projectbluefin/actions/pull/4')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  [ -z "$(output_issue_number)" ]
}

@test "refuses to choose between two issues from the trusted author" {
  write_pages "[[$(issue_json 3 "$TITLE" 'github-actions[bot]'),
                 $(issue_json 5 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -ne 0 ]
  [ -z "$(output_issue_number)" ]
  [[ "$output" == *"refusing to select one"* ]]
  [[ "$output" == *"#3, #5"* ]]
}

@test "honours a configured bot author instead of the default" {
  export AUTHOR="renovate[bot]"
  write_pages "[[$(issue_json 3 "$TITLE" 'github-actions[bot]'),
                 $(issue_json 4 "$TITLE" 'renovate[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  [ "$(output_issue_number)" = "4" ]
}

@test "matches the title exactly rather than as a prefix" {
  write_pages "[[$(issue_json 3 "${TITLE} on main" 'github-actions[bot]'),
                 $(issue_json 8 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  [ "$(output_issue_number)" = "8" ]
}

@test "matches titles containing regex metacharacters literally" {
  export TITLE='[CI] (nightly) Tests failed?'
  local unrelated
  unrelated=$(issue_json 2 '[CI] nightly Tests failed' 'github-actions[bot]')
  write_pages "[[${unrelated}, $(issue_json 8 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  [ "$(output_issue_number)" = "8" ]
}

@test "rejects an empty author instead of matching any account" {
  export AUTHOR=""
  write_pages "[[$(issue_json 3 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -ne 0 ]
  [ -z "$(output_issue_number)" ]
  [[ "$output" == *"empty author"* ]]
}

@test "does not let a newline in the title start its own workflow command" {
  export TITLE=$'[CI] Tests failed\n::error::spoofed'
  write_pages "[[$(issue_json 3 "$TITLE" 'github-actions[bot]'),
                 $(issue_json 5 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -ne 0 ]
  [[ "$output" == *"refusing to select one"* ]]
  [[ "$output" != *$'\n'"::error::spoofed"* ]]
}

@test "rejects an unknown issue state before calling the API" {
  export STATE="everything"

  run bash "$SCRIPT"

  [ "$status" -ne 0 ]
  [ -z "$(output_issue_number)" ]
  [ ! -f "${MOCK_DIR}/gh_calls" ]
}

@test "finds the trusted issue on a later page" {
  write_pages "[[$(issue_json 9 "$TITLE" 'mallory')],
                [$(issue_json 3 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  [ "$(output_issue_number)" = "3" ]
}

@test "requests the configured issue state from the REST endpoint" {
  export STATE="open"
  write_pages "[[$(issue_json 3 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  grep -q 'repos/projectbluefin/actions/issues?state=open&per_page=100' "${MOCK_DIR}/gh_calls"
  grep -q -- '--paginate' "${MOCK_DIR}/gh_calls"
  grep -q -- '--slurp' "${MOCK_DIR}/gh_calls"
}

@test "fails the step when the issues API call fails" {
  # An empty issue_number tells the caller to open a new alert issue, so a
  # lookup that could not read the issues must fail, not report "none".
  cat > "${MOCK_DIR}/gh" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${MOCK_DIR}/gh_calls"
echo "HTTP 502: Bad Gateway" >&2
exit 1
MOCK
  chmod +x "${MOCK_DIR}/gh"

  run bash "$SCRIPT"

  [ "$status" -ne 0 ]
  [ -f "${MOCK_DIR}/gh_calls" ]
  [ "$(grep -c '^issue_number=' "$GITHUB_OUTPUT")" = 0 ]
}

@test "retries a transient API failure and still finds the alert issue" {
  # A brief GitHub outage must not drop the alert (#840): the read-only listing
  # is retried, and the second, healthy call reports the real issue.
  cat > "${MOCK_DIR}/gh" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${MOCK_DIR}/gh_calls"
count_file="${MOCK_DIR}/gh_count"
count=$(cat "$count_file" 2>/dev/null || echo 0)
count=$((count + 1))
printf '%s' "$count" > "$count_file"
if [ "$count" -eq 1 ]; then
  echo "HTTP 503: No server is currently available to service your request" >&2
  exit 1
fi
cat "${PAGES_FILE}"
MOCK
  chmod +x "${MOCK_DIR}/gh"
  write_pages "[[$(issue_json 3 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  [ "$(output_issue_number)" = "3" ]
  [ "$(wc -l < "${MOCK_DIR}/gh_calls")" -eq 2 ]
  [[ "$output" == *"attempt 1/3"* ]]
}

@test "stops retrying after the configured attempt count and still fails" {
  export FIND_ALERT_ATTEMPTS=2
  cat > "${MOCK_DIR}/gh" <<'MOCK'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "${MOCK_DIR}/gh_calls"
echo "HTTP 503: No server is currently available to service your request" >&2
exit 1
MOCK
  chmod +x "${MOCK_DIR}/gh"

  run bash "$SCRIPT"

  [ "$status" -ne 0 ]
  [ "$(wc -l < "${MOCK_DIR}/gh_calls")" -eq 2 ]
  [ "$(grep -c '^issue_number=' "$GITHUB_OUTPUT")" = 0 ]
  [[ "$output" == *"Could not list issues after 2 attempt(s)"* ]]
}

@test "does not let a newline in the author start its own workflow command" {
  export AUTHOR=$'github-actions[bot]\n::error::spoofed'
  write_pages "[[$(issue_json 3 "$TITLE" 'github-actions[bot]')]]"

  run bash "$SCRIPT"

  [ "$status" -eq 0 ]
  [ -z "$(output_issue_number)" ]
  [[ "$output" == *"No issue created by"* ]]
  [[ "$output" != *$'\n'"::error::spoofed"* ]]
}
