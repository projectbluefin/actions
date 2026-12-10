import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import {
  parseIssueNumbers,
  hasValidOptIn,
  chooseState,
  canonicalLabels,
  isSameRepositoryHead,
  targetNumbers,
  desiredState,
  buildAnnouncement,
  hasTrustedMarkerComment,
  main,
  CORRECTIVE_MARKER,
  ANNOUNCEMENT_MARKER,
  TRUSTED_COMMENT_AUTHOR,
} from '../../.github/actions/design-enforcement/index.js';

test('parses closing references from a pull request body', () => {
  assert.deepEqual(parseIssueNumbers('Fixes #12 and closes https://github.com/org/repo/issues/34'), [12, 34]);
});

test('requires a checked clanker opt-in and every required field', () => {
  const body = '- [x] Request Clanker queue\n\n### What happened?\nSomething broke\n\n### Affected area\nCI';
  assert.equal(hasValidOptIn(body, [['What happened?'], ['Affected area']]), true);
  assert.equal(hasValidOptIn(body.replace('[x]', '[ ]'), [['What happened?'], ['Affected area']]), false);
  assert.equal(hasValidOptIn(body.replace('Something broke', ''), [['What happened?'], ['Affected area']]), false);
});

test('repairs invalid workflow label combinations to discussion', () => {
  assert.equal(chooseState(['1-triage', '2-discussing']), '2-discussing');
  assert.equal(chooseState(['3-human-queue', '3-clanker-queue']), '2-discussing');
  assert.equal(chooseState([]), '2-discussing');
  assert.equal(chooseState(['4-review']), '4-review');
});

test('announcement starts with required text and has one hidden marker', () => {
  const body = buildAnnouncement('https://example.test/hive', 42);
  assert.equal(body.startsWith('This issue is now in the `clanker-queue` and will be doled out to the community army. Check https://example.test/hive to find out more. Good Hunting.'), true);
  assert.equal(body.match(new RegExp(ANNOUNCEMENT_MARKER, 'g')).length, 1);
  assert.match(body, /Next action:.*#42/);
});

test('corrective marker is distinct from announcement marker', () => {
  assert.notEqual(CORRECTIVE_MARKER, ANNOUNCEMENT_MARKER);
});


test('canonical labels remove all metadata and retain only state overlays', () => {
  assert.deepEqual(canonicalLabels(['kind/bug', '1-triage', 'blocked', 'hold']), ['1-triage', 'blocked']);
});

const sameRepo = { head: { repo: { full_name: 'org/repo' } }, base: { repo: { full_name: 'org/repo' } } };
const forkRepo = { head: { repo: { full_name: 'someone/repo' } }, base: { repo: { full_name: 'org/repo' } } };

test('PR processing targets the PR itself and linked issues', () => {
  const event = { pull_request: { number: 77, body: 'Closes #12', ...sameRepo } };
  assert.deepEqual(targetNumbers('pull_request', event), [
    { number: 77, pullRequest: true },
    { number: 12, pullRequest: false },
  ]);
});

test('fork pull requests cannot steer linked-issue relabeling through their body', () => {
  const fork = { pull_request: { number: 77, body: 'Closes #12 fixes #13', ...forkRepo } };
  assert.deepEqual(targetNumbers('pull_request_target', fork), [{ number: 77, pullRequest: true }]);
  const deletedFork = { pull_request: { number: 77, body: 'Closes #12', head: { repo: null }, base: sameRepo.base } };
  assert.deepEqual(targetNumbers('pull_request_target', deletedFork), [{ number: 77, pullRequest: true }]);
  assert.deepEqual(targetNumbers('pull_request_target', { pull_request: { number: 77, body: 'Closes #12' } }), [
    { number: 77, pullRequest: true },
  ]);
});

test('same-repository head detection is exact and fail-closed', () => {
  assert.equal(isSameRepositoryHead(sameRepo), true);
  assert.equal(isSameRepositoryHead({ ...forkRepo }), false);
  assert.equal(isSameRepositoryHead({ head: { repo: { full_name: 'ORG/repo' } }, base: sameRepo.base }), true);
  assert.equal(isSameRepositoryHead({}), false);
});

test('explicit Clanker PR label survives labeled events but not normal review transitions', () => {
  assert.equal(desiredState({ pullRequest: true, action: 'labeled', labels: ['3-clanker-queue'] }), '3-clanker-queue');
  assert.equal(desiredState({ pullRequest: true, action: 'opened', labels: ['3-clanker-queue'] }), '4-review');
  assert.equal(desiredState({ reviewLinkedIssue: true, action: 'opened', labels: ['3-human-queue'] }), '4-review');
});

test('issue label conflicts conservatively repair to discussion', () => {
  assert.equal(desiredState({ pullRequest: false, action: 'labeled', labels: ['3-human-queue', '3-clanker-queue'] }), '2-discussing');
});

test('marker comment detection ignores comments authored by other accounts', () => {
  const outsider = { user: { login: 'outsider' }, body: `spoofed\n\n${ANNOUNCEMENT_MARKER}` };
  const bot = { user: { login: TRUSTED_COMMENT_AUTHOR }, body: `real\n\n${ANNOUNCEMENT_MARKER}` };
  assert.equal(hasTrustedMarkerComment([outsider], ANNOUNCEMENT_MARKER), false);
  assert.equal(hasTrustedMarkerComment([{ user: null, body: ANNOUNCEMENT_MARKER }], ANNOUNCEMENT_MARKER), false);
  assert.equal(hasTrustedMarkerComment([{ user: { login: TRUSTED_COMMENT_AUTHOR }, body: null }], ANNOUNCEMENT_MARKER), false);
  assert.equal(hasTrustedMarkerComment([outsider, bot], ANNOUNCEMENT_MARKER), true);
  assert.equal(hasTrustedMarkerComment([outsider], CORRECTIVE_MARKER), false);
});

async function runMainWithMock({ eventName, eventPayload, issue, comments }) {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'design-enforcement-'));
  const eventPath = path.join(tmpDir, 'event.json');
  fs.writeFileSync(eventPath, JSON.stringify(eventPayload));

  const postedComments = [];
  const originalFetch = globalThis.fetch;
  const savedEnv = {
    GITHUB_TOKEN: process.env.GITHUB_TOKEN,
    GITHUB_REPOSITORY: process.env.GITHUB_REPOSITORY,
    GITHUB_EVENT_PATH: process.env.GITHUB_EVENT_PATH,
    GITHUB_EVENT_NAME: process.env.GITHUB_EVENT_NAME,
    INPUT_REQUIRED_FIELD_GROUPS: process.env.INPUT_REQUIRED_FIELD_GROUPS,
    INPUT_HIVE_CONTRIBUTE_URL: process.env.INPUT_HIVE_CONTRIBUTE_URL,
  };

  process.env.GITHUB_TOKEN = 'test-token';
  process.env.GITHUB_REPOSITORY = 'org/repo';
  process.env.GITHUB_EVENT_PATH = eventPath;
  process.env.GITHUB_EVENT_NAME = eventName;
  process.env.INPUT_REQUIRED_FIELD_GROUPS = '[]';
  process.env.INPUT_HIVE_CONTRIBUTE_URL = 'https://example.test/hive';

  globalThis.fetch = async (url, options = {}) => {
    const method = options.method || 'GET';
    if (method === 'GET' && url.endsWith(`/issues/${issue.number}`)) {
      return new Response(JSON.stringify(issue), { status: 200 });
    }
    if (method === 'PUT' && url.endsWith(`/issues/${issue.number}/labels`)) {
      return new Response(JSON.stringify([]), { status: 200 });
    }
    if (method === 'GET' && url.includes(`/issues/${issue.number}/comments`)) {
      return new Response(JSON.stringify(comments), { status: 200 });
    }
    if (method === 'POST' && url.endsWith(`/issues/${issue.number}/comments`)) {
      postedComments.push(JSON.parse(options.body).body);
      return new Response(JSON.stringify({ id: 999 }), { status: 201 });
    }
    throw new Error(`Unexpected fetch: ${method} ${url}`);
  };

  try {
    await main();
  } finally {
    globalThis.fetch = originalFetch;
    for (const [key, value] of Object.entries(savedEnv)) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
  return postedComments;
}

test('main still posts corrective comment when only an outsider posted the corrective marker', async () => {
  const posted = await runMainWithMock({
    eventName: 'issues',
    eventPayload: { action: 'labeled', issue: { number: 12 } },
    issue: { number: 12, labels: ['1-triage', '2-discussing'], body: '' },
    comments: [{ user: { login: 'outsider' }, body: `fake\n\n${CORRECTIVE_MARKER}` }],
  });
  assert.equal(posted.length, 1);
  assert.ok(posted[0].includes(CORRECTIVE_MARKER));
});

test('main skips corrective comment when github-actions[bot] already posted the corrective marker', async () => {
  const posted = await runMainWithMock({
    eventName: 'issues',
    eventPayload: { action: 'labeled', issue: { number: 12 } },
    issue: { number: 12, labels: ['1-triage', '2-discussing'], body: '' },
    comments: [{ user: { login: TRUSTED_COMMENT_AUTHOR }, body: `real\n\n${CORRECTIVE_MARKER}` }],
  });
  assert.deepEqual(posted, []);
});

test('main still posts clanker announcement when only an outsider posted the announcement marker', async () => {
  const posted = await runMainWithMock({
    eventName: 'issues',
    eventPayload: { action: 'labeled', issue: { number: 42 } },
    issue: { number: 42, labels: ['3-clanker-queue'], body: '' },
    comments: [{ user: { login: 'outsider' }, body: `fake\n\n${ANNOUNCEMENT_MARKER}` }],
  });
  assert.equal(posted.length, 1);
  assert.ok(posted[0].includes(ANNOUNCEMENT_MARKER));
});

test('main skips clanker announcement when github-actions[bot] already posted the announcement marker', async () => {
  const posted = await runMainWithMock({
    eventName: 'issues',
    eventPayload: { action: 'labeled', issue: { number: 42 } },
    issue: { number: 42, labels: ['3-clanker-queue'], body: '' },
    comments: [{ user: { login: TRUSTED_COMMENT_AUTHOR }, body: `real\n\n${ANNOUNCEMENT_MARKER}` }],
  });
  assert.deepEqual(posted, []);
});
