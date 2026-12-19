---
name: thin-caller-gate
description: Enforce the thin-caller size contract on workflows that delegate to projectbluefin/actions reusables. Use when adding or reviewing a caller workflow, wiring the gate into a consumer repo's CI, or answering why a reusable caller is too large.
metadata:
  type: reference
---

# Thin-Caller Gate in the projectbluefin Actions Factory

## When to Use

Use when reviewing or adding a GitHub Actions workflow that `uses:` a
`projectbluefin/actions` **reusable workflow**, when wiring the gate into a
consumer repo's CI, or when a caller workflow is growing and someone asks
whether it should be extracted into a reusable instead.

## When NOT to Use

- Do not use it for workflows that call only third-party actions or
  `projectbluefin/actions` **composite actions** (`bootc-build/*`). A workflow
  that orchestrates composite actions as steps alongside other logic is not
  the "thin pointer to a reusable" pattern this gate targets — see
  `file_uses_projectbluefin` in `scripts/validate_thin_caller.py` for the
  detection scope.
- Do not use it to measure the reusable implementations themselves
  (`reusable-*.yml`, `bootc-build/*/action.yml`) — those are the extraction
  target, not callers.
- Do not rely on an advisory report as a substitute for the pre-merge gate;
  the gate is meant to fail the build.

## Core Process

1. A caller workflow is any file under `.github/workflows/` with an active
   (non-comment) `uses:` line referencing a
   `projectbluefin/actions/.github/workflows/*` reusable.
2. Count its effective lines (non-blank, non-comment). The threshold is 50.
3. Run the canonical validator:

   ```bash
   python3 scripts/validate_thin_caller.py --max-lines 50 --root .
   ```

   Exit 0 passes; exit 1 lists each violating workflow and its line count.
4. On a violation, extract the logic into a reusable workflow in
   `projectbluefin/actions`, advance `@v1`, and keep the caller thin.

## Enforcing in a consumer repo (issue #546)

The provider repo (`projectbluefin/actions` itself) has no active caller
workflows, so running the gate here is vacuous — it can never catch the
violations it was written for (`promote-testing-to-main.yml` growing to 106
lines in bluefin was the motivating case, issue #411). The gate must run
*in the consumer repo's own PR checks* to block pre-merge.

`.github/workflows/reusable-thin-caller-gate.yml` publishes the check as a
`workflow_call` reusable. Consumer repos opt in with a **job** — reusable
workflows can only be invoked at `jobs.<id>.uses`, never as a step:

```yaml
jobs:
  thin-caller-gate:
    uses: projectbluefin/actions/.github/workflows/reusable-thin-caller-gate.yml@v1
```

The reusable sources the validator via explicit `workflow_call` inputs
(`actions_repository`, `actions_ref`), defaulting to `projectbluefin/actions`
at the commit the caller pinned this reusable to (`job.workflow_sha`),
instead of a value baked into the checkout step. A consumer that
later pins a `@v2` of this reusable inherits that version's own defaults;
nothing here silently drifts to whatever `@v1` happens to point at
independently of the ref the consumer actually invoked. Every consumer
enforces the identical rule from one source of truth. A caller workflow that
exceeds the 50-line threshold now fails a check before it reaches that
consumer's `main`/`testing` branch.

To validate a fork or branch of this reusable itself (as opposed to a normal
consumer opt-in), override the inputs:

```yaml
jobs:
  thin-caller-gate:
    uses: <fork>/actions/.github/workflows/reusable-thin-caller-gate.yml@<sha>
    with:
      actions_repository: <fork>/actions
      actions_ref: <sha>
```

## Common Rationalizations

- "It's only a few lines over." — drift is cumulative; a 55-line caller today
  is a 120-line monolith before anyone notices (the original `promote
  -testing-to-main.yml`).
- "The caller is large because the reusable is incomplete." — that is a signal
  to grow the reusable, not to excuse the caller.
- "Our workflow calls a composite action, not a reusable, so it's fine to be
  long." — correct, and intentional: the gate only flags
  `.github/workflows/*` delegation. Composite-action orchestration (e.g.
  bluefin's `pr-validation.yml` calling `bootc-build/validate-pr`) is out of
  scope by design.

## Red Flags

- A caller workflow that reads like a job definition rather than a pointer.
- New `uses: projectbluefin/actions/.github/workflows/...` lines added to an
  already-thick caller.
- A consumer repo that has not opted into `reusable-thin-caller-gate.yml`
  while siblings have — it is drifting from the contract.
- Copying the opt-in snippet as a step (`- uses: ...`) instead of a job —
  GitHub Actions rejects `workflow_call` reusables used at step level, so the
  gate silently never runs.

## Verification

- `python3 scripts/validate_thin_caller.py --max-lines 50 --root .` exits 0.
- `pytest tests/` passes; the reusable's structure, job-level opt-in example,
  and configurable script source are covered by
  `tests/test_reusable_thin_caller_gate.py`; the comment-skip /
  composite-action-exclusion cases are covered by
  `tests/test_validate_thin_caller.py`.
- `.github/workflows/actionlint.yml` lints the reusable workflow on every PR.
