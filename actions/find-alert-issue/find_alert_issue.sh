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
# API call fails, or more than one issue created by AUTHOR matches.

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

paginated=$(gh api --paginate --slurp \
  "repos/${GH_REPO}/issues?state=${STATE}&per_page=100")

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
