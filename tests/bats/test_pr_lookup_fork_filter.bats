#!/usr/bin/env bats
# Tests that head-branch PR lookups ignore cross-repository (fork) PRs across:
#   1. .github/workflows/reusable-promote-squash.yml — step "Upsert promotion PR" (id: upsert)
#   2. .github/workflows/reusable-promote-squash.yml — step "Rebuild squash promotion branch" (id: rebuild, queue-entry guard)
#   3. .github/workflows/reusable-pkg-cadence.yml    — step "Commit cadence files and open a PR"
#
# Each test executes the real `run:` script parsed from the workflow YAML against
# a `gh` mock that projects only the fields requested via `--json` / GraphQL
# `nodes { ... }` and honors GraphQL `first: N` slicing. Dropping either the
# `isCrossRepository` field request, the `select(.isCrossRepository | not)` jq
# filter, or `first: 20` in any of the three lookups causes these tests to fail.

setup() {
  TEST_TMP="$(mktemp -d)"
  export TEST_TMP
  export MOCK_DIR="${TEST_TMP}/bin"
  mkdir -p "$MOCK_DIR"
  export PATH="${MOCK_DIR}:${PATH}"

  export GITHUB_OUTPUT="${TEST_TMP}/github_output"
  touch "$GITHUB_OUTPUT"

  export GITHUB_REPOSITORY="projectbluefin/bluefin"
  export PROMOTION_BRANCH="auto/promote-testing-to-main"
  export PROMOTION_REVIEWER="projectbluefin/maintainers"
  export TARGET_BRANCH="main"
  export SOURCE_BRANCH="testing"
  export GH_TOKEN="mock-token"
  export PR_TITLE="chore: promote testing to main"
  export PR_BODY_FILE="${TEST_TMP}/pr-body.md"
  echo "Promotion body" > "$PR_BODY_FILE"

  export GH_LOG_FILE="${TEST_TMP}/gh_calls.log"
  export GIT_LOG_FILE="${TEST_TMP}/git_calls.log"
  export GIT_PUSH_LOG_FILE="${TEST_TMP}/git_push_calls.log"
  export PR_LIST_RESPONSE_FILE="${TEST_TMP}/pr_list.json"
  export GRAPHQL_RESPONSE_FILE="${TEST_TMP}/graphql.json"

  # Faithful mock `gh`:
  # - `gh pr list`: projects only fields requested in `--json`, then runs real `jq -r` on `-q`/`--jq`.
  # - `gh api graphql`: slices `nodes` to GraphQL `first: N`, strips `isCrossRepository`
  #   unless the query asks for it, then runs real `jq -c` on `--jq`.
  # - `gh pr edit` / `gh pr create` / `gh pr view`: log calls and return synthetic responses.
  cat > "${MOCK_DIR}/gh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
echo "gh $*" >> "${GH_LOG_FILE}"

if [ "${1:-}" = "pr" ] && [ "${2:-}" = "list" ]; then
  json_fields=""
  jq_filter=""
  shift 2
  while [ $# -gt 0 ]; do
    case "$1" in
      --json)
        json_fields="$2"
        shift 2
        ;;
      -q|--jq)
        jq_filter="$2"
        shift 2
        ;;
      *)
        shift
        ;;
    esac
  done
  projected=$(python3 -c '
import json, sys
fields = [f.strip() for f in sys.argv[1].split(",") if f.strip()]
with open(sys.argv[2], encoding="utf-8") as fh:
    items = json.load(fh)
if fields:
    items = [{k: item[k] for k in fields if k in item} for item in items]
print(json.dumps(items))
' "$json_fields" "$PR_LIST_RESPONSE_FILE")
  if [ -n "$jq_filter" ]; then
    printf '%s\n' "$projected" | jq -r "$jq_filter"
  else
    printf '%s\n' "$projected"
  fi
  exit 0
fi

if [ "${1:-}" = "pr" ] && [ "${2:-}" = "create" ]; then
  echo "https://github.com/${GITHUB_REPOSITORY}/pull/1001"
  exit 0
fi

if [ "${1:-}" = "pr" ] && [ "${2:-}" = "edit" ]; then
  exit 0
fi

if [ "${1:-}" = "pr" ] && [ "${2:-}" = "view" ]; then
  pr_num="$3"
  jq_filter=""
  shift 3
  while [ $# -gt 0 ]; do
    case "$1" in
      -q|--jq)
        jq_filter="$2"
        shift 2
        ;;
      *)
        shift
        ;;
    esac
  done
  payload=$(printf '{"url":"https://github.com/%s/pull/%s"}' "${GITHUB_REPOSITORY}" "${pr_num}")
  if [ -n "$jq_filter" ]; then
    printf '%s\n' "$payload" | jq -r "$jq_filter"
  else
    printf '%s\n' "$payload"
  fi
  exit 0
fi

if [ "${1:-}" = "api" ] && [ "${2:-}" = "graphql" ]; then
  query=""
  jq_filter=""
  shift 2
  while [ $# -gt 0 ]; do
    case "$1" in
      -f)
        case "$2" in
          query=*) query="${2#query=}" ;;
        esac
        shift 2
        ;;
      -q|--jq)
        jq_filter="$2"
        shift 2
        ;;
      *)
        shift
        ;;
    esac
  done
  projected=$(python3 -c '
import json, re, sys
query, path = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as fh:
    data = json.load(fh)
nodes = data["data"]["repository"]["pullRequests"]["nodes"]
m = re.search(r"\bfirst\s*:\s*(\d+)", query)
if m:
    nodes = nodes[: int(m.group(1))]
if not re.search(r"\bisCrossRepository\b", query):
    nodes = [{k: v for k, v in n.items() if k != "isCrossRepository"} for n in nodes]
data["data"]["repository"]["pullRequests"]["nodes"] = nodes
print(json.dumps(data))
' "$query" "$GRAPHQL_RESPONSE_FILE")
  if [ -n "$jq_filter" ]; then
    printf '%s\n' "$projected" | jq -c "$jq_filter"
  else
    printf '%s\n' "$projected"
  fi
  exit 0
fi

echo "mock gh: unexpected invocation: $*" >&2
exit 1
EOF
  chmod +x "${MOCK_DIR}/gh"

  # Minimal mock `git` for rebuild and cadence steps.
  cat > "${MOCK_DIR}/git" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
echo "git $*" >> "${GIT_LOG_FILE}"
if [ "${1:-}" = "push" ]; then
  echo "git $*" >> "${GIT_PUSH_LOG_FILE}"
fi
case "${1:-}" in
  rev-parse)
    echo "different_tree_sha_1234567890"
    exit 0
    ;;
  write-tree)
    echo "0123456789abcdef0123456789abcdef01234567"
    exit 0
    ;;
  diff)
    if [ "${2:-}" = "--cached" ] && [ "${3:-}" = "--quiet" ]; then
      exit 1
    fi
    exit 0
    ;;
  *)
    exit 0
    ;;
esac
EOF
  chmod +x "${MOCK_DIR}/git"
}

teardown() {
  rm -rf "$TEST_TMP"
}

get_output() {
  grep "^$1=" "$GITHUB_OUTPUT" | tail -1 | cut -d= -f2-
}

load_promote_step() {
  local step_id="$1"
  local workflow_file="${BATS_TEST_DIRNAME}/../../.github/workflows/reusable-promote-squash.yml"
  python3 -c '
import sys, yaml
workflow_file, step_id = sys.argv[1], sys.argv[2]
with open(workflow_file, encoding="utf-8") as fh:
    wf = yaml.safe_load(fh)
step = next(s for s in wf["jobs"]["promote"]["steps"] if s.get("id") == step_id)
script = step["run"]
script = script.replace("${{ github.repository }}", "projectbluefin/bluefin")
script = script.replace("${{ steps.rebuild.outputs.promoted }}", "true")
print(script)
' "$workflow_file" "$step_id"
}

load_cadence_commit_step() {
  local workflow_file="${BATS_TEST_DIRNAME}/../../.github/workflows/reusable-pkg-cadence.yml"
  python3 -c '
import sys, yaml
workflow_file = sys.argv[1]
with open(workflow_file, encoding="utf-8") as fh:
    wf = yaml.safe_load(fh)
step = next(
    s for s in wf["jobs"]["update-cadence"]["steps"]
    if s.get("name") == "Commit cadence files and open a PR"
)
script = step["run"]
script = script.replace("${{ inputs.repo }}", "projectbluefin/bluefin-lts")
script = script.replace("${{ inputs.intervals_file }}", "files/pkg-intervals.tsv")
print(script)
' "$workflow_file"
}

# --- 1. Promotion upsert (reusable-promote-squash.yml, id: upsert) ---

@test "promotion upsert ignores fork-only PR and creates a new official PR" {
  cat > "$PR_LIST_RESPONSE_FILE" <<'JSON'
[
  {"number": 999, "isCrossRepository": true}
]
JSON

  UPSERT_LOGIC=$(load_promote_step upsert)
  run bash -c "$UPSERT_LOGIC"
  [ "$status" -eq 0 ]
  [ "$(get_output pr_number)" = "1001" ]

  run grep -E '^gh pr create ' "$GH_LOG_FILE"
  [ "$status" -eq 0 ]

  run grep -E '^gh pr edit 999 ' "$GH_LOG_FILE"
  [ "$status" -eq 1 ]
}

@test "promotion upsert ignores leading fork PR and updates the same-repository PR" {
  cat > "$PR_LIST_RESPONSE_FILE" <<'JSON'
[
  {"number": 999, "isCrossRepository": true},
  {"number": 42, "isCrossRepository": false}
]
JSON

  UPSERT_LOGIC=$(load_promote_step upsert)
  run bash -c "$UPSERT_LOGIC"
  [ "$status" -eq 0 ]
  [ "$(get_output pr_number)" = "42" ]

  run grep -E '^gh pr edit 42 ' "$GH_LOG_FILE"
  [ "$status" -eq 0 ]

  run grep -E '^gh pr edit 999 ' "$GH_LOG_FILE"
  [ "$status" -eq 1 ]

  run grep -E '^gh pr create ' "$GH_LOG_FILE"
  [ "$status" -eq 1 ]
}

# --- 2. Queue-entry guard (reusable-promote-squash.yml, id: rebuild) ---

@test "queue-entry guard ignores leading fork PR and detects queued same-repository PR" {
  cat > "$GRAPHQL_RESPONSE_FILE" <<'JSON'
{
  "data": {
    "repository": {
      "pullRequests": {
        "nodes": [
          {
            "id": "PR_fork_999",
            "number": 999,
            "isCrossRepository": true,
            "url": "https://github.com/projectbluefin/bluefin/pull/999",
            "mergeQueueEntry": null
          },
          {
            "id": "PR_official_1115",
            "number": 1115,
            "isCrossRepository": false,
            "url": "https://github.com/projectbluefin/bluefin/pull/1115",
            "mergeQueueEntry": {
              "id": "MQE_official_1115",
              "state": "QUEUED"
            }
          }
        ]
      }
    }
  }
}
JSON

  REBUILD_LOGIC=$(load_promote_step rebuild)
  run bash -c "$REBUILD_LOGIC"
  [ "$status" -eq 0 ]
  [ "$(get_output promoted)" = "false" ]
  [ "$(get_output pr_number)" = "1115" ]
  [ "$(get_output pr_url)" = "https://github.com/projectbluefin/bluefin/pull/1115" ]
  [ ! -f "$GIT_PUSH_LOG_FILE" ]
}

@test "queue-entry guard ignores fork-only PR and proceeds to rebuild" {
  cat > "$GRAPHQL_RESPONSE_FILE" <<'JSON'
{
  "data": {
    "repository": {
      "pullRequests": {
        "nodes": [
          {
            "id": "PR_fork_999",
            "number": 999,
            "isCrossRepository": true,
            "url": "https://github.com/projectbluefin/bluefin/pull/999",
            "mergeQueueEntry": {
              "id": "MQE_spoofed",
              "state": "QUEUED"
            }
          }
        ]
      }
    }
  }
}
JSON

  REBUILD_LOGIC=$(load_promote_step rebuild)
  run bash -c "$REBUILD_LOGIC"
  [ "$status" -eq 0 ]
  [ "$(get_output promoted)" = "true" ]
  [ -f "$GIT_PUSH_LOG_FILE" ]
}

# --- 3. Cadence lookup (reusable-pkg-cadence.yml) ---

@test "cadence lookup ignores fork-only PR and creates a new cadence PR" {
  mkdir -p "${TEST_TMP}/consumer"
  cat > "$PR_LIST_RESPONSE_FILE" <<'JSON'
[
  {"number": 888, "isCrossRepository": true}
]
JSON

  CADENCE_LOGIC=$(load_cadence_commit_step)
  run bash -c "cd '${TEST_TMP}' && ${CADENCE_LOGIC}"
  [ "$status" -eq 0 ]

  run grep -E '^gh pr create ' "$GH_LOG_FILE"
  [ "$status" -eq 0 ]
}

@test "cadence lookup ignores leading fork PR and recognizes existing same-repository PR" {
  mkdir -p "${TEST_TMP}/consumer"
  cat > "$PR_LIST_RESPONSE_FILE" <<'JSON'
[
  {"number": 888, "isCrossRepository": true},
  {"number": 55, "isCrossRepository": false}
]
JSON

  CADENCE_LOGIC=$(load_cadence_commit_step)
  run bash -c "cd '${TEST_TMP}' && ${CADENCE_LOGIC}"
  [ "$status" -eq 0 ]
  [[ "$output" == *"Updated existing open cadence PR"* ]]

  run grep -E '^gh pr create ' "$GH_LOG_FILE"
  [ "$status" -eq 1 ]
}
