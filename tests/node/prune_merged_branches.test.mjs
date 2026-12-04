import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

// Run the workflow's own inline script, not a copy of it: an edit to the step
// that changes what gets deleted must break these tests.
const workflow = readFileSync(
  new URL('../../.github/workflows/prune-merged-branches.yml', import.meta.url),
  'utf8',
);
const SCRIPT_MARKER = '          script: |\n';
const start = workflow.indexOf(SCRIPT_MARKER);
assert.notEqual(start, -1, 'prune-merged-branches.yml no longer has an inline script block');
const script = workflow.slice(start + SCRIPT_MARKER.length);

const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

function mergedPr(number, sha) {
  return { number, merged_at: '2026-01-01T00:00:00Z', head: { sha } };
}

function branch(name, sha) {
  return { name, commit: { sha } };
}

// Stubs the `github`, `context` and `core` globals actions/github-script
// provides, keyed by the same `owner:branch` head filter the script queries.
async function prune({ branches, closed = {}, open = {} }) {
  const deleted = [];
  const info = [];
  const lookups = [];
  const github = {
    rest: {
      repos: {
        listBranches: async () => ({ data: branches }),
      },
      pulls: {
        list: async ({ state, head }) => {
          lookups.push(`${state} ${head}`);
          return { data: (state === 'open' ? open : closed)[head] ?? [] };
        },
      },
      git: {
        deleteRef: async ({ ref }) => {
          deleted.push(ref);
        },
      },
    },
  };
  const context = { repo: { owner: 'org', repo: 'repo' } };
  const core = {
    info: (message) => info.push(message),
    warning: (message) => info.push(`warning: ${message}`),
  };

  await new AsyncFunction('github', 'context', 'core', script)(github, context, core);

  return { deleted, info, lookups };
}

test('deletes a branch whose merged PR head is still its tip and that no open PR uses', async () => {
  const { deleted, info } = await prune({
    branches: [branch('fix/done', 'aaa')],
    closed: { 'org:fix/done': [mergedPr(1, 'aaa')] },
  });

  assert.deepEqual(deleted, ['heads/fix/done']);
  assert.match(info.at(-1), /deleted: 1, skipped \(no merged PR\): 0, kept \(still in use\): 0/);
});

test('keeps a branch that an open PR still uses', async () => {
  const { deleted, info } = await prune({
    branches: [branch('renovate/github-actions-(non-major)', 'aaa')],
    closed: { 'org:renovate/github-actions-(non-major)': [mergedPr(773, 'aaa')] },
    open: { 'org:renovate/github-actions-(non-major)': [{ number: 775 }] },
  });

  assert.deepEqual(deleted, []);
  assert.ok(info.some((line) => line.includes('Kept branch') && line.includes('#775')));
  assert.match(info.at(-1), /kept \(still in use\): 1/);
});

test('keeps a branch whose tip moved after the merged PR', async () => {
  const { deleted, info } = await prune({
    branches: [branch('fix/continued', 'bbb')],
    closed: { 'org:fix/continued': [mergedPr(1, 'aaa')] },
  });

  assert.deepEqual(deleted, []);
  assert.ok(info.some((line) => line.includes('tip moved since PR #1 merged')));
  assert.match(info.at(-1), /kept \(still in use\): 1/);
});

test('an open PR and a moved tip count once as kept', async () => {
  const { deleted, info } = await prune({
    branches: [branch('fix/continued', 'bbb')],
    closed: { 'org:fix/continued': [mergedPr(1, 'aaa')] },
    open: { 'org:fix/continued': [{ number: 2 }] },
  });

  assert.deepEqual(deleted, []);
  assert.match(info.at(-1), /deleted: 0, .* kept \(still in use\): 1$/);
});

test('does not delete when the newest closed PR was closed without merging', async () => {
  const { deleted, info } = await prune({
    branches: [branch('fix/abandoned', 'aaa')],
    closed: { 'org:fix/abandoned': [{ number: 3, merged_at: null, head: { sha: 'aaa' } }] },
  });

  assert.deepEqual(deleted, []);
  assert.match(info.at(-1), /deleted: 0, skipped \(no merged PR\): 1/);
});

test('leaves the default and release branches alone', async () => {
  const { deleted, lookups } = await prune({
    branches: [branch('main', 'aaa'), branch('v1', 'aaa')],
  });

  assert.deepEqual(deleted, []);
  assert.deepEqual(lookups, []);
});

test('prunes only the finished branch in a mixed set', async () => {
  const { deleted, info } = await prune({
    branches: [
      branch('fix/done', 'aaa'),
      branch('fix/continued', 'bbb'),
      branch('fix/abandoned', 'ccc'),
    ],
    closed: {
      'org:fix/done': [mergedPr(1, 'aaa')],
      'org:fix/continued': [mergedPr(2, 'aaa')],
      'org:fix/abandoned': [{ number: 3, merged_at: null, head: { sha: 'ccc' } }],
    },
  });

  assert.deepEqual(deleted, ['heads/fix/done']);
  assert.match(info.at(-1), /deleted: 1, skipped \(no merged PR\): 1, kept \(still in use\): 1$/);
});
