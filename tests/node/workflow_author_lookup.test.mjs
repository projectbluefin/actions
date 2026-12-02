import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;

// Extract the workflow's real inline `script: |` block for a named step so any
// regression in the workflow file itself fails these tests.
function extractStepScript(workflowRelPath, stepName, templateSubs = {}) {
  const content = readFileSync(new URL(workflowRelPath, import.meta.url), 'utf8');
  const lines = content.split('\n');
  const stepHeader = `      - name: ${stepName}`;
  const stepIdx = lines.findIndex((line) => line === stepHeader);
  assert.notEqual(stepIdx, -1, `${workflowRelPath} is missing step '${stepName}'`);

  let scriptLineIdx = -1;
  for (let i = stepIdx + 1; i < lines.length; i += 1) {
    if (/^\s*-\s+name:\s/.test(lines[i]) || (/^\s{2}\S/.test(lines[i]) && !lines[i].startsWith('    '))) {
      break;
    }
    if (lines[i] === '          script: |') {
      scriptLineIdx = i;
      break;
    }
  }
  assert.notEqual(scriptLineIdx, -1, `${workflowRelPath} step '${stepName}' has no inline script block`);

  const scriptLines = [];
  for (let i = scriptLineIdx + 1; i < lines.length; i += 1) {
    const line = lines[i];
    if (line === '') {
      scriptLines.push('');
      continue;
    }
    if (!line.startsWith('            ')) {
      break;
    }
    scriptLines.push(line.slice(12));
  }

  let script = scriptLines.join('\n');
  for (const [expr, value] of Object.entries(templateSubs)) {
    script = script.replaceAll(expr, value);
  }
  assert.doesNotMatch(script, /\$\{\{/, `Unsubstituted GitHub Actions expression in '${stepName}'`);
  return script;
}

const EXECUTE_RELEASE_COMMENT_SCRIPT = extractStepScript(
  '../../.github/workflows/reusable-execute-release.yml',
  'Update sticky comment with promotion result',
);
const EXECUTE_RELEASE_CLOSE_LEGACY_SCRIPT = extractStepScript(
  '../../.github/workflows/reusable-execute-release.yml',
  'Close legacy failure issues',
);
const RELEASE_REMINDER_SCRIPT = extractStepScript(
  '../../.github/workflows/reusable-release-reminder.yml',
  'Update sticky reminder comment when release is overdue',
);
const PROMOTE_CLOSE_FAILURE_SCRIPT = extractStepScript(
  '../../.github/workflows/reusable-promote-squash.yml',
  'Close stale failure issue',
);
const PROMOTE_REPORT_FAILURE_SCRIPT = extractStepScript(
  '../../.github/workflows/reusable-promote-squash.yml',
  'Open or update failure issue',
  {
    '${{ needs.promote.outputs.testing_sha }}': 'abc1234',
    '${{ needs.promote.outputs.pr_url }}': 'https://github.com/org/repo/pull/10',
  },
);
const PROMOTE_REPORT_GATE_FAILURE_SCRIPT = extractStepScript(
  '../../.github/workflows/reusable-promote-squash.yml',
  'Open or update release gate issue',
  {
    '${{ needs.promote.outputs.source_sha }}': 'def5678',
    '${{ needs.promote.outputs.pr_url }}': 'https://github.com/org/repo/pull/10',
  },
);
const PROMOTE_CLOSE_GATE_FAILURE_SCRIPT = extractStepScript(
  '../../.github/workflows/reusable-promote-squash.yml',
  'Close stale release gate issue',
);

function makeCore() {
  const info = [];
  return {
    info: (msg) => info.push(msg),
    warning: (msg) => info.push(`warning: ${msg}`),
    messages: info,
  };
}

async function runWithEnv(env, fn) {
  const saved = {};
  for (const [k, v] of Object.entries(env)) {
    saved[k] = process.env[k];
    process.env[k] = v;
  }
  try {
    return await fn();
  } finally {
    for (const [k, v] of Object.entries(saved)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  }
}

// --- reusable-execute-release.yml: sticky status comment ---

test('execute-release sticky comment ignores an outsider comment carrying the marker', async () => {
  const created = [];
  const updated = [];
  const comments = [
    {
      id: 99,
      user: { login: 'outsider' },
      body: '<!-- release-status-marker -->\n<!-- release-reminder-start -->\nINJECTED BY OUTSIDER\n<!-- release-reminder-end -->',
    },
  ];
  const github = {
    paginate: async () => comments,
    rest: {
      issues: {
        listComments: Symbol('listComments'),
        updateComment: async (args) => updated.push(args),
        createComment: async (args) => created.push(args),
      },
    },
  };
  const context = {
    repo: { owner: 'org', repo: 'repo' },
    actor: 'release-bot',
    payload: { pull_request: { number: 42 } },
  };
  const core = makeCore();

  await runWithEnv(
    {
      DIGESTS_JSON: '{"bluefin":"sha256:1234567890abcdef1234567890abcdef"}',
      PROMOTED_SHA: 'deadbeef',
      VARIANTS_JSON: '[{"image":"bluefin","source_tag":"testing","target_tag":"stable"}]',
    },
    () => new AsyncFunction('github', 'context', 'core', EXECUTE_RELEASE_COMMENT_SCRIPT)(github, context, core),
  );

  assert.deepEqual(updated, []);
  assert.equal(created.length, 1);
  assert.equal(created[0].issue_number, 42);
  assert.doesNotMatch(created[0].body, /INJECTED BY OUTSIDER/);
});

test('execute-release sticky comment updates github-actions[bot] even when outsider posted first', async () => {
  const created = [];
  const updated = [];
  const comments = [
    {
      id: 99,
      user: { login: 'outsider' },
      body: '<!-- release-status-marker -->\n<!-- release-reminder-start -->\nINJECTED\n<!-- release-reminder-end -->',
    },
    {
      id: 100,
      user: { login: 'github-actions[bot]' },
      body: '<!-- release-status-marker -->\n<!-- release-reminder-start -->\nREAL REMINDER\n<!-- release-reminder-end -->',
    },
  ];
  const github = {
    paginate: async () => comments,
    rest: {
      issues: {
        listComments: Symbol('listComments'),
        updateComment: async (args) => updated.push(args),
        createComment: async (args) => created.push(args),
      },
    },
  };
  const context = {
    repo: { owner: 'org', repo: 'repo' },
    actor: 'release-bot',
    payload: { pull_request: { number: 42 } },
  };
  const core = makeCore();

  await runWithEnv(
    { DIGESTS_JSON: '{}', PROMOTED_SHA: 'deadbeef', VARIANTS_JSON: '[]' },
    () => new AsyncFunction('github', 'context', 'core', EXECUTE_RELEASE_COMMENT_SCRIPT)(github, context, core),
  );

  assert.deepEqual(created, []);
  assert.equal(updated.length, 1);
  assert.equal(updated[0].comment_id, 100);
  assert.match(updated[0].body, /REAL REMINDER/);
  assert.doesNotMatch(updated[0].body, /INJECTED/);
});

// --- reusable-execute-release.yml: close legacy failure issues ---

test('execute-release close-legacy-failure-issues closes only github-actions[bot] issues', async () => {
  const closed = [];
  const issues = [
    { number: 10, title: 'ci: weekly release failure', user: { login: 'outsider' } },
    { number: 11, title: 'ci: weekly release failure', user: { login: 'github-actions[bot]' }, pull_request: {} },
    { number: 12, title: 'ci: weekly release failure', user: { login: 'github-actions[bot]' } },
    { number: 13, title: 'unrelated', user: { login: 'github-actions[bot]' } },
  ];
  const github = {
    paginate: async () => issues,
    rest: {
      issues: {
        listForRepo: Symbol('listForRepo'),
        update: async (args) => closed.push(args),
      },
    },
  };
  const context = { repo: { owner: 'org', repo: 'repo' } };
  const core = makeCore();

  await new AsyncFunction('github', 'context', 'core', EXECUTE_RELEASE_CLOSE_LEGACY_SCRIPT)(github, context, core);

  assert.deepEqual(
    closed.map((entry) => entry.issue_number),
    [12],
  );
});

// --- reusable-release-reminder.yml: sticky reminder comment ---

test('release-reminder ignores an outsider comment carrying the marker and does not copy its gate section', async () => {
  const created = [];
  const updated = [];
  const listReleases = Symbol('listReleases');
  const listPulls = Symbol('listPulls');
  const listComments = Symbol('listComments');
  const github = {
    paginate: async (endpoint) => {
      if (endpoint === listReleases) return [{ published_at: '2020-01-01T00:00:00Z' }];
      if (endpoint === listPulls) return [{ number: 55 }];
      if (endpoint === listComments) {
        return [
          {
            id: 77,
            user: { login: 'outsider' },
            body: '<!-- release-status-marker -->\n<!-- release-gate-start -->\nFORGED GATE\n<!-- release-gate-end -->',
          },
        ];
      }
      throw new Error('Unexpected paginate endpoint');
    },
    rest: {
      repos: { listReleases },
      pulls: { list: listPulls },
      issues: {
        listComments,
        updateComment: async (args) => updated.push(args),
        createComment: async (args) => created.push(args),
      },
    },
  };
  const context = { repo: { owner: 'org', repo: 'repo' } };
  const core = makeCore();

  await runWithEnv(
    { DAYS_WARN: '7', DAYS_ESCALATE: '14' },
    () => new AsyncFunction('github', 'context', 'core', RELEASE_REMINDER_SCRIPT)(github, context, core),
  );

  assert.deepEqual(updated, []);
  assert.equal(created.length, 1);
  assert.equal(created[0].issue_number, 55);
  assert.doesNotMatch(created[0].body, /FORGED GATE/);
});

test('release-reminder updates github-actions[bot] comment even when outsider posted first', async () => {
  const created = [];
  const updated = [];
  const listReleases = Symbol('listReleases');
  const listPulls = Symbol('listPulls');
  const listComments = Symbol('listComments');
  const github = {
    paginate: async (endpoint) => {
      if (endpoint === listReleases) return [{ published_at: '2020-01-01T00:00:00Z' }];
      if (endpoint === listPulls) return [{ number: 55 }];
      if (endpoint === listComments) {
        return [
          {
            id: 77,
            user: { login: 'outsider' },
            body: '<!-- release-status-marker -->\n<!-- release-gate-start -->\nFORGED GATE\n<!-- release-gate-end -->',
          },
          {
            id: 78,
            user: { login: 'github-actions[bot]' },
            body: '<!-- release-status-marker -->\n<!-- release-gate-start -->\nREAL GATE\n<!-- release-gate-end -->',
          },
        ];
      }
      throw new Error('Unexpected paginate endpoint');
    },
    rest: {
      repos: { listReleases },
      pulls: { list: listPulls },
      issues: {
        listComments,
        updateComment: async (args) => updated.push(args),
        createComment: async (args) => created.push(args),
      },
    },
  };
  const context = { repo: { owner: 'org', repo: 'repo' } };
  const core = makeCore();

  await runWithEnv(
    { DAYS_WARN: '7', DAYS_ESCALATE: '14' },
    () => new AsyncFunction('github', 'context', 'core', RELEASE_REMINDER_SCRIPT)(github, context, core),
  );

  assert.deepEqual(created, []);
  assert.equal(updated.length, 1);
  assert.equal(updated[0].comment_id, 78);
  assert.match(updated[0].body, /REAL GATE/);
  assert.doesNotMatch(updated[0].body, /FORGED GATE/);
});

// --- reusable-promote-squash.yml: failure and gate-failure issues ---

for (const { label, script, title } of [
  {
    label: 'promote-squash close-failure',
    script: PROMOTE_CLOSE_FAILURE_SCRIPT,
    title: 'ci: testing→main promotion conflict',
  },
  {
    label: 'promote-squash close-gate-failure',
    script: PROMOTE_CLOSE_GATE_FAILURE_SCRIPT,
    title: 'ci: testing→main release gate blocked',
  },
]) {
  test(`${label} ignores outsider issues and PRs with the alert title`, async () => {
    const updated = [];
    const github = {
      paginate: async () => [
        { number: 1, title, user: { login: 'outsider' } },
        { number: 2, title, user: { login: 'github-actions[bot]' }, pull_request: {} },
      ],
      rest: {
        issues: {
          listForRepo: Symbol('listForRepo'),
          update: async (args) => updated.push(args),
        },
      },
    };
    const context = { repo: { owner: 'org', repo: 'repo' } };
    const core = makeCore();

    await new AsyncFunction('github', 'context', 'core', script)(github, context, core);
    assert.deepEqual(updated, []);
  });

  test(`${label} closes github-actions[bot] issue even when outsider issue is listed first`, async () => {
    const updated = [];
    const github = {
      paginate: async () => [
        { number: 1, title, user: { login: 'outsider' } },
        { number: 3, title, user: { login: 'github-actions[bot]' } },
      ],
      rest: {
        issues: {
          listForRepo: Symbol('listForRepo'),
          update: async (args) => updated.push(args),
        },
      },
    };
    const context = { repo: { owner: 'org', repo: 'repo' } };
    const core = makeCore();

    await new AsyncFunction('github', 'context', 'core', script)(github, context, core);
    assert.equal(updated.length, 1);
    assert.equal(updated[0].issue_number, 3);
    assert.equal(updated[0].state, 'closed');
  });
}

for (const { label, script, title } of [
  {
    label: 'promote-squash report-failure',
    script: PROMOTE_REPORT_FAILURE_SCRIPT,
    title: 'ci: testing→main promotion conflict',
  },
  {
    label: 'promote-squash report-gate-failure',
    script: PROMOTE_REPORT_GATE_FAILURE_SCRIPT,
    title: 'ci: testing→main release gate blocked',
  },
]) {
  test(`${label} opens a new issue instead of overwriting an outsider issue or PR`, async () => {
    const created = [];
    const updated = [];
    const github = {
      paginate: async () => [
        { number: 1, title, user: { login: 'outsider' } },
        { number: 2, title, user: { login: 'github-actions[bot]' }, pull_request: {} },
      ],
      rest: {
        issues: {
          listForRepo: Symbol('listForRepo'),
          update: async (args) => updated.push(args),
          create: async (args) => created.push(args),
        },
      },
    };
    const context = {
      serverUrl: 'https://github.com',
      runId: 12345,
      repo: { owner: 'org', repo: 'repo' },
    };
    const core = makeCore();

    await new AsyncFunction('github', 'context', 'core', script)(github, context, core);
    assert.deepEqual(updated, []);
    assert.equal(created.length, 1);
    assert.equal(created[0].title, title);
  });

  test(`${label} updates github-actions[bot] issue even when outsider issue is listed first`, async () => {
    const created = [];
    const updated = [];
    const github = {
      paginate: async () => [
        { number: 1, title, user: { login: 'outsider' } },
        { number: 4, title, user: { login: 'github-actions[bot]' } },
      ],
      rest: {
        issues: {
          listForRepo: Symbol('listForRepo'),
          update: async (args) => updated.push(args),
          create: async (args) => created.push(args),
        },
      },
    };
    const context = {
      serverUrl: 'https://github.com',
      runId: 12345,
      repo: { owner: 'org', repo: 'repo' },
    };
    const core = makeCore();

    await new AsyncFunction('github', 'context', 'core', script)(github, context, core);
    assert.deepEqual(created, []);
    assert.equal(updated.length, 1);
    assert.equal(updated[0].issue_number, 4);
  });
}
