"""Run the shipped tag checks and notes request against a local GitHub CLI stub."""
import os
from pathlib import Path
import subprocess

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
ACTION = yaml.safe_load((ROOT / 'bootc-build/create-release/action.yml').read_text())
STEPS = {s['name']: s for s in ACTION['runs']['steps']}
NOTES = 'Fetch GitHub generate-notes'
VERIFY = 'Verify published release tag'
SHA = 'a' * 40


def test_image_workflow_forwards_optional_target_and_returns_exact_tag():
    workflow = yaml.load((ROOT / '.github/workflows/reusable-release.yml').read_text(), Loader=yaml.BaseLoader)
    interface = workflow['on']['workflow_call']
    job = workflow['jobs']['image-release']
    create = next(s for s in job['steps'] if s.get('uses') == '$/bootc-build/create-release')
    assert interface['inputs']['target_sha']['default'] == ACTION['inputs']['target-sha']['default'] == ''
    assert create['with']['target-sha'] == "${{ inputs.target_sha || (inputs.sbom_digest_binding && steps.build_run.outputs.sha) || '' }}"
    for name in (NOTES, 'Create GitHub Release', VERIFY):
        assert STEPS[name]['env']['TARGET_SHA'] == '${{ inputs.target-sha }}'
    assert job['outputs']['release_tag'] == create['with']['tag'] == '${{ steps.meta.outputs.tag }}'
    assert interface['outputs']['release_tag']['value'] == '${{ jobs.image-release.outputs.release_tag }}'


@pytest.fixture
def run_step(tmp_path):
    gh = tmp_path / 'gh'
    gh.write_text('''#!/bin/bash
set -eu
echo "$*" >> calls
case "$2" in
  */matching-refs/tags/*) echo "$REFS"; exit "$LOOKUP_STATUS" ;;
  */commits/refs/tags/*) echo "$ACTUAL" ;;
  */generate-notes) echo '{"body":"notes"}' ;;
  *) exit 90 ;;
esac
''')
    gh.chmod(0o700)

    def run(step=NOTES, **overrides):
        env = dict(os.environ, PATH=f'{tmp_path}:{os.environ["PATH"]}', REPO='example/image',
                   TAG='stable-new', PREV_TAG='stable-old', TARGET_SHA=SHA, ACTUAL=SHA,
                   REFS='[{"ref":"refs/tags/stable-newer"}]', LOOKUP_STATUS='0')
        result = subprocess.run(['bash', '-c', STEPS[step]['run']], env=env | overrides,
                                cwd=tmp_path, capture_output=True, text=True, timeout=5)
        log = tmp_path / 'calls'
        return result, log.read_text() if log.exists() else ''
    return run


def test_target_and_previous_tag_are_both_sent(run_step):
    result, calls = run_step()
    assert result.returncode == 0, result.stderr
    assert 'commits/' not in calls  # prefix match is not the release tag
    assert f'previous_tag_name=stable-old --raw-field target_commitish={SHA}' in calls


def test_omitted_target_preserves_old_request(run_step):
    result, calls = run_step(TARGET_SHA='')
    assert result.returncode == 0
    assert calls.splitlines() == ['api repos/example/image/releases/generate-notes --method POST '
                                  '--field tag_name=stable-new --field previous_tag_name=stable-old']


@pytest.mark.parametrize('overrides', [
    {'TARGET_SHA': 'testing'}, {'LOOKUP_STATUS': '1'},
    {'REFS': '[{"ref":"refs/tags/stable-new"}]', 'ACTUAL': 'b' * 40},
])
def test_bad_target_or_lookup_stops_before_notes(run_step, overrides):
    result, calls = run_step(**overrides)
    assert result.returncode != 0
    assert 'generate-notes' not in calls


def test_matching_tag_can_be_reused(run_step):
    result, calls = run_step(REFS='[{"ref":"refs/tags/stable-new"}]')
    assert result.returncode == 0
    assert 'commits/refs/tags/stable-new' in calls and 'generate-notes' in calls


def test_published_tag_is_checked_again_for_races(run_step):
    assert run_step(VERIFY)[0].returncode == 0
    assert run_step(VERIFY, ACTUAL='b' * 40)[0].returncode != 0
