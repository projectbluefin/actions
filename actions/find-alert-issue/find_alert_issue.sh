#!/usr/bin/env bash
# Called by actions/find-alert-issue/action.yml — inputs arrive as env vars:
#   GH_TOKEN, GH_REPO, TITLE, AUTHOR, STATE, GITHUB_OUTPUT
#
# Selects the alert issue this repository's automation created, by exact title
# AND creator. The title is data a stranger can choose, so a title-only match
# lets an outsider shadow the lookup (projectbluefin/actions#812).
#
# Writes issue_number to GITHUB_OUTPUT; leaves it empty when no issue created
# by AUTHOR matches. Exits non-zero when AUTHOR is empty, STATE is unknown, the
# API call fails on every attempt, or more than one issue created by AUTHOR
# matches.
#
# A transient GitHub outage (5xx, dropped connection) must not drop the alert:
# the read-only listing is retried before the step fails
# (projectbluefin/actions#840). Retries never turn an unreadable list into "no
# issue" — once every attempt fails the step still fails, so the caller does
# not open a duplicate.
#
# FIND_ALERT_ATTEMPTS (default 3) and FIND_ALERT_RETRY_DELAY (default 2
# seconds) exist so tests can run without sleeping; leave them unset in
# workflows.

set -euo pipefail

: "${GH_REPO:?GH_REPO must name the repository (owner/name)}"
: "${TITLE:?title is required}"
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"

AUTHOR="${AUTHOR:-}"
STATE="${STATE:-all}"

if [ -z "$AUTHOR" ]; then
  echo "::error::author must name the account that created the issue; an empty author would match any account"
  exit 2
fi

case "$STATE" in
  all | open | closed) ;;
  *)
    echo "::error::state must be all, open or closed (got '${STATE}')"
    exit 2
    ;;
esac

# TITLE and AUTHOR are data a stranger can influence. Strip line breaks before
# echoing them so a crafted title cannot start a workflow command of its own.
SAFE_TITLE=${TITLE//$'\r'/ }
SAFE_TITLE=${SAFE_TITLE//$'\n'/ }
SAFE_AUTHOR=${AUTHOR//$'\r'/ }
SAFE_AUTHOR=${SAFE_AUTHOR//$'\n'/}

ATTEMPTS="${FIND_ALERT_ATTEMPTS:-3}"
RETRY_DELAY="${FIND_ALERT_RETRY_DELAY:-2}"

case "$ATTEMPTS" in
  '' | *[!0-9]* | 0)
    echo "::error::FIND_ALERT_ATTEMPTS must be a positive whole number (got '${ATTEMPTS}')"
    exit 2
    ;;
esac
case "$RETRY_DELAY" in
  '' | *[!0-9]*)
    echo "::error::FIND_ALERT_RETRY_DELAY must be a whole number of seconds (got '${RETRY_DELAY}')"
    exit 2
    ;;
esac

gh_stderr=$(mktemp)
trap 'rm -f "$gh_stderr"' EXIT

attempt=1
while :; do
  if paginated=$(gh api --paginate --slurp \
      "repos/${GH_REPO}/issues?state=${STATE}&per_page=100" 2>"$gh_stderr"); then
    break
  fi

  if [ "$attempt" -ge "$ATTEMPTS" ]; then
    echo "::error::Could not list issues after ${ATTEMPTS} attempt(s); failing instead of reporting 'no alert issue' from an unreadable list"
    sed 's/^/  /' "$gh_stderr" >&2 || true
    exit 1
  fi

  echo "::warning::Issues API call failed (attempt ${attempt}/${ATTEMPTS}); retrying in ${RETRY_DELAY}s"
  if [ "$RETRY_DELAY" -gt 0 ]; then
    sleep "$RETRY_DELAY"
  fi
  attempt=$((attempt + 1))
done

matches=$(jq -c \
  --arg author "$AUTHOR" \
  --arg title "$TITLE" '
    [ .[][]
    | select(.pull_request == null)
    | select(.user.login == $author)
    | select(.title == $title)
    | .number
    ]
  ' <<<"$paginated")

count=$(jq 'length' <<<"$matches")

# More than one issue from the trusted account is ambiguous on purpose: never
# guess which one the alert owns. This refusal predates the creator filter and
# must stay (an unreadable state would otherwise pick an arbitrary issue).
if [ "$count" -gt 1 ]; then
  echo "::error::Multiple issues created by '${SAFE_AUTHOR}' match the title '${SAFE_TITLE}'; refusing to select one: $(jq -r 'map("#\(.)") | join(", ")' <<<"$matches")"
  exit 1
fi

issue_number=$(jq -r '.[0] // empty' <<<"$matches")

if [ -n "$issue_number" ]; then
  echo "Found alert issue #${issue_number} created by '${SAFE_AUTHOR}'"
else
  echo "No issue created by '${SAFE_AUTHOR}' matches the title; the caller should open a new one"
fi

echo "issue_number=${issue_number}" >> "$GITHUB_OUTPUT"
