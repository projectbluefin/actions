import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

// Runs the real inline script from the workflow against a stubbed API.
const workflow = readFileSync(
  new URL('../../.github/workflows/prune-merged-branches.yml', import.meta.url),
  'utf8',
);
const marker = '          script: |\n';
const start = workflow.indexOf(marker);
assert.notEqual(start, -1, 'workflow has no inline script');
const script = workflow.slice(start + marker.length);

const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;

async function prune({ branch, sha, closed, open }) {
  const deleted = [];
  const github = {
    rest: {
      repos: {
        listBranches: async () => ({ data: [{ name: branch, commit: { sha } }] }),
      },
      pulls: {
        list: async ({ state, head }) => {
          assert.equal(head, `org:${branch}`);
          return { data: state === 'open' ? open : closed };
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
  const core = { info() {}, warning() {} };
  await new AsyncFunction('github', 'context', 'core', script)(github, context, core);
  return deleted;
}

const merged = { number: 1, merged_at: '2026-01-01T00:00:00Z', head: { sha: 'aaa' } };

test('deletes a branch whose tip is the merged head and no open PR uses it', async () => {
  const deleted = await prune({ branch: 'fix/done', sha: 'aaa', closed: [merged], open: [] });
  assert.deepEqual(deleted, ['heads/fix/done']);
});

test('keeps a reused branch that has moved since its PR merged', async () => {
  const deleted = await prune({ branch: 'fix/reused', sha: 'bbb', closed: [merged], open: [] });
  assert.deepEqual(deleted, []);
});

test('keeps a branch that an open PR uses', async () => {
  const deleted = await prune({
    branch: 'renovate/tools',
    sha: 'aaa',
    closed: [merged],
    open: [{ number: 2 }],
  });
  assert.deepEqual(deleted, []);
});

test('keeps a branch whose closed PR was not merged', async () => {
  const closed = [{ ...merged, merged_at: null }];
  const deleted = await prune({ branch: 'fix/abandoned', sha: 'aaa', closed, open: [] });
  assert.deepEqual(deleted, []);
});
