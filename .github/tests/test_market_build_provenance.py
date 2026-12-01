import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

import pytest
import yaml

from plugin.neko_plugin_cli.templates.generator import PluginSpec, render_release_workflow

ROOT = Path(__file__).resolve().parents[2]
PINNED = re.compile(r'[^@\s]+@[a-f0-9]{40}')


def workflow():
    return yaml.safe_load((ROOT / '.github/workflows/plugin-market-release.yml').read_text())


def test_only_the_isolated_signing_job_can_request_an_identity():
    jobs = workflow()['jobs']
    build, plugin_tests, evidence, sign = jobs['release'], jobs['plugin-tests'], jobs['evidence'], jobs['attest']
    assert build['permissions'] == {'contents': 'read'}
    assert plugin_tests['permissions'] == {'contents': 'read'}
    assert plugin_tests['needs'] == 'release'
    assert evidence['permissions'] == {'contents': 'read'}
    assert sign['permissions'] == {'contents': 'write', 'id-token': 'write', 'attestations': 'write'}
    assert evidence['needs'] == ['release', 'plugin-tests']
    assert sign['needs'] == 'evidence'
    assert all('run' not in step for step in sign['steps'])
    assert not any('upload-artifact' in step.get('uses', '') for step in plugin_tests['steps'])
    assert all(PINNED.fullmatch(step['uses']) for step in plugin_tests['steps'] if 'uses' in step)
    for job in (evidence, sign):
        assert not any('checkout' in step.get('uses', '') for step in job['steps'])
        assert all(PINNED.fullmatch(step['uses']) for step in job['steps'] if 'uses' in step)


def test_evidence_is_written_outside_the_job_that_runs_plugin_code():
    jobs = workflow()['jobs']
    build_steps = [step['name'] for step in jobs['release']['steps']]
    test_steps = [step['name'] for step in jobs['plugin-tests']['steps']]
    assert 'Write Market evidence' not in build_steps
    assert 'Run plugin tests' not in build_steps
    assert 'Sync plugin dependencies' in build_steps
    assert 'market-evidence.json' not in jobs['release']['steps'][-1]['with']['path']
    release_check = next(s for s in jobs['release']['steps'] if s.get('name') == 'Market release check')
    assert '--skip-tests' in release_check['run']
    assert build_steps.index('Checkout N.E.K.O') < build_steps.index('Sync plugin dependencies')
    assert build_steps.index('Mount plugin into N.E.K.O tree') < build_steps.index('Sync plugin dependencies')
    assert build_steps.index('Sync plugin dependencies') < build_steps.index('Market release check')
    # Values handed to the evidence job are fixed before plugin code runs.
    outputs = jobs['release']['outputs']
    assert outputs['neko-commit'] == '${{ steps.neko.outputs.commit }}'
    assert outputs['plugin-directory'] == '${{ steps.mount.outputs.plugin-directory }}'
    assert outputs['package-name'] == '${{ steps.mount.outputs.package-name }}'
    assert jobs['plugin-tests']['outputs']['neko-commit'] == '${{ steps.neko.outputs.commit }}'
    assert jobs['plugin-tests']['env']['MARKET_PACKAGE_NAME'] == '${{ needs.release.outputs.package-name }}'
    assert 'Sync plugin dependencies' not in test_steps
    download_release = next(
        s for s in jobs['plugin-tests']['steps'] if s.get('name') == 'Download exact release build output'
    )
    assert download_release['with']['artifact-ids'] == '${{ needs.release.outputs.artifact-id }}'
    assert 'name' not in download_release['with']
    assert test_steps.index('Checkout N.E.K.O') < test_steps.index('Mount plugin into N.E.K.O tree')
    assert (
        test_steps.index('Mount plugin into N.E.K.O tree')
        < test_steps.index('Download exact release build output')
        < test_steps.index('Restore release vendor payload')
        < test_steps.index('Run plugin tests')
    )
    env = jobs['evidence']['env']
    assert env['NEKO_COMMIT'] == '${{ needs.release.outputs.neko-commit }}'
    assert env['PLUGIN_TESTS_NEKO_COMMIT'] == '${{ needs.plugin-tests.outputs.neko-commit }}'
    assert env['MARKET_PACKAGE_NAME'] == '${{ needs.release.outputs.package-name }}'
    steps = jobs['evidence']['steps']
    assert steps[0]['with']['artifact-ids'] == '${{ needs.release.outputs.artifact-id }}'
    assert [step['name'] for step in steps].index('Write Market evidence') == 1


def test_release_workflow_restricts_neko_ref_to_main_or_semver_release_tags():
    jobs = workflow()['jobs']
    for job_name in ('release', 'plugin-tests'):
        steps = jobs[job_name]['steps']
        validate = next(s for s in steps if s.get('name') == 'Validate workflow inputs')
        checkout_neko = next(s for s in steps if s.get('name') == 'Checkout N.E.K.O')
        verify_neko = next(s for s in steps if s.get('name') == 'Verify N.E.K.O checkout ref')
        assert 'refs/heads/main' in validate['run']
        assert 'refs/tags/' in validate['run']
        assert 'neko-checkout-ref=' in validate['run']
        assert checkout_neko['with']['ref'] == '${{ steps.validate.outputs.neko-checkout-ref }}'
        assert 'git -C neko rev-parse HEAD' in verify_neko['run']
        assert "git -C neko rev-parse 'FETCH_HEAD^{commit}'" in verify_neko['run']
        if job_name == 'plugin-tests':
            assert 'CANONICAL_NEKO_REF="$RELEASE_NEKO_COMMIT"' in validate['run']
            assert 'RELEASE_NEKO_COMMIT' in verify_neko['run']


def _find_bash() -> str | None:
    if sys.platform == 'win32':
        git_bin = shutil.which('git')
        if git_bin:
            candidate = Path(git_bin).resolve().parents[1] / 'bin' / 'bash.exe'
            if candidate.is_file():
                return str(candidate)
        return None
    return shutil.which('bash')


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.com', *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding='utf-8',
        check=True,
    )
    return result.stdout.strip()


def test_verify_neko_checkout_ref_handles_annotated_tags_lightweight_tags_branches_and_mismatches(tmp_path):
    bash_bin = _find_bash()
    if bash_bin is None or shutil.which('git') is None:
        pytest.skip('bash and git are required')

    upstream = tmp_path / 'upstream'
    upstream.mkdir()
    _git(upstream, 'init', '--initial-branch=main')
    (upstream / 'README.md').write_text('one\n', encoding='utf-8')
    _git(upstream, 'add', 'README.md')
    _git(upstream, 'commit', '-m', 'first')
    first_commit = _git(upstream, 'rev-parse', 'HEAD')
    _git(upstream, 'tag', 'v0.9.0')

    (upstream / 'README.md').write_text('two\n', encoding='utf-8')
    _git(upstream, 'add', 'README.md')
    _git(upstream, 'commit', '-m', 'second')
    target_commit = _git(upstream, 'rev-parse', 'HEAD')
    _git(upstream, 'tag', 'v1.0.0')
    _git(upstream, 'tag', '-a', 'v1.0.1', '-m', 'annotated release tag')
    annotated_tag_obj = _git(upstream, 'rev-parse', 'v1.0.1')
    assert annotated_tag_obj != target_commit

    jobs = workflow()['jobs']
    verify_scripts = {
        job_name: next(s['run'] for s in jobs[job_name]['steps'] if s.get('name') == 'Verify N.E.K.O checkout ref')
        for job_name in ('release', 'plugin-tests')
    }

    for idx, (canonical_ref, expect_tag_obj) in enumerate(
        [('refs/heads/main', False), ('refs/tags/v1.0.0', False), ('refs/tags/v1.0.1', True)]
    ):
        workdir = tmp_path / f'case-{idx}'
        neko_dir = workdir / 'neko'
        neko_dir.mkdir(parents=True)
        _git(neko_dir, 'init')
        _git(neko_dir, 'fetch', '--no-tags', '--depth=1', upstream.as_uri(), f'+{canonical_ref}:{canonical_ref}')
        _git(neko_dir, 'checkout', '--force', 'FETCH_HEAD^{commit}')

        if expect_tag_obj:
            assert _git(neko_dir, 'rev-parse', 'FETCH_HEAD') == annotated_tag_obj
            assert _git(neko_dir, 'rev-parse', 'HEAD') == target_commit

        for job_name, script in verify_scripts.items():
            env = {
                'PATH': os.environ.get('PATH', ''),
                'CANONICAL_NEKO_REF': canonical_ref,
                'NEKO_COMMIT': target_commit,
            }
            if job_name == 'plugin-tests':
                env['RELEASE_NEKO_COMMIT'] = target_commit
            res = subprocess.run([bash_bin, '-c', script], cwd=workdir, env=env, capture_output=True, text=True)
            assert res.returncode == 0, f'{job_name} failed on {canonical_ref}: {res.stderr}'

            bad_commit_env = {**env, 'NEKO_COMMIT': first_commit}
            bad_commit = subprocess.run(
                [bash_bin, '-c', script], cwd=workdir, env=bad_commit_env, capture_output=True, text=True
            )
            assert bad_commit.returncode != 0
            assert 'HEAD mismatch' in bad_commit.stderr

            if job_name == 'plugin-tests':
                bad_release_env = {**env, 'RELEASE_NEKO_COMMIT': first_commit}
                bad_release = subprocess.run(
                    [bash_bin, '-c', script], cwd=workdir, env=bad_release_env, capture_output=True, text=True
                )
                assert bad_release.returncode != 0
                assert 'does not match release commit' in bad_release.stderr

        # Refetch another ref without moving HEAD so FETCH_HEAD diverges from HEAD.
        _git(neko_dir, 'fetch', '--no-tags', '--depth=1', upstream.as_uri(), '+refs/tags/v0.9.0:refs/tags/v0.9.0')
        for job_name, script in verify_scripts.items():
            env = {
                'PATH': os.environ.get('PATH', ''),
                'CANONICAL_NEKO_REF': canonical_ref,
                'NEKO_COMMIT': target_commit,
            }
            if job_name == 'plugin-tests':
                env['RELEASE_NEKO_COMMIT'] = target_commit
            bad_fetch = subprocess.run([bash_bin, '-c', script], cwd=workdir, env=env, capture_output=True, text=True)
            assert bad_fetch.returncode != 0
            assert 'does not match FETCH_HEAD' in bad_fetch.stderr

    # Simulate plugin-tests pinning main to RELEASE_NEKO_COMMIT via SHA checkout.
    sha_workdir = tmp_path / 'case-sha'
    sha_neko = sha_workdir / 'neko'
    sha_neko.mkdir(parents=True)
    _git(sha_neko, 'init')
    _git(sha_neko, 'fetch', '--no-tags', '--depth=1', upstream.as_uri(), target_commit)
    _git(sha_neko, 'checkout', '--force', 'FETCH_HEAD^{commit}')
    sha_env = {
        'PATH': os.environ.get('PATH', ''),
        'CANONICAL_NEKO_REF': target_commit,
        'NEKO_COMMIT': target_commit,
        'RELEASE_NEKO_COMMIT': target_commit,
    }
    sha_res = subprocess.run(
        [bash_bin, '-c', verify_scripts['plugin-tests']], cwd=sha_workdir, env=sha_env, capture_output=True, text=True
    )
    assert sha_res.returncode == 0, sha_res.stderr


def test_signer_consumes_the_exact_immutable_evidence_artifact():
    jobs = workflow()['jobs']
    assert jobs['release']['outputs']['artifact-id'] == '${{ steps.build-output.outputs.artifact-id }}'
    assert jobs['evidence']['outputs']['artifact-id'] == '${{ steps.signing-input.outputs.artifact-id }}'
    steps = jobs['attest']['steps']
    assert steps[0]['with']['artifact-ids'] == '${{ needs.evidence.outputs.artifact-id }}'
    assert 'name' not in steps[0]['with']
    attestation = next(step for step in steps if 'attest-build-provenance@' in step.get('uses', ''))
    assert 'signed-output/market-evidence.json' in attestation['with']['subject-path']
    assert 'signed-output/*.neko-plugin' in attestation['with']['subject-path']


def test_generated_callers_allow_attestation_permissions():
    for caller in (
        render_release_workflow(PluginSpec(plugin_id='demo')),
        (ROOT / 'plugin/plugins/lifekit/.github/workflows/release.yml').read_text(),
    ):
        permissions = yaml.safe_load(caller)['permissions']
        assert permissions['id-token'] == 'write'
        assert permissions['attestations'] == 'write'


def test_retries_replace_only_the_published_evidence_artifact():
    jobs = workflow()['jobs']
    sign = jobs['attest']
    upload = next(step for step in sign['steps'] if step['name'] == 'Upload Market evidence')
    assert upload['with']['overwrite'] is True
    assert sign['timeout-minutes'] >= 30
    # Overwriting the build or signing input would break a later attest retry by artifact id.
    assert all('overwrite' not in job['steps'][-1]['with'] for job in (jobs['release'], jobs['evidence']))
    # Valid plugin ids never contain '-', so the first '-' of the evidence name ends the id and
    # the rest is fixed; the run-scoped names have a different fixed remainder for every id.
    assert '[[ ! "$PLUGIN_ID" =~ ^[a-z][a-z0-9_]*$ ]]' in jobs['release']['steps'][0]['run']
    context = {'github.run_id': '123', 'github.run_attempt': '1', 'inputs.plugin-id': 'a_plugin_id'}
    remainders = {
        resolve(jobs['release']['steps'][-1]['with']['name'], context).split('-', 1)[1],
        resolve(jobs['evidence']['steps'][-1]['with']['name'], context).split('-', 1)[1],
        resolve(upload['with']['name'], context).split('-', 1)[1],
    }
    assert remainders == {'build-123-1', 'signing-input-123-1', 'market-evidence'}
    assert resolve(upload['with']['name'], context) == 'a_plugin_id-market-evidence'


def test_checkouts_in_the_plugin_code_job_leave_no_credentials():
    for job_name in ('release', 'plugin-tests'):
        steps = workflow()['jobs'][job_name]['steps']
        checkouts = [step for step in steps if step.get('uses', '').startswith('actions/checkout@')]
        assert len(checkouts) == 2
        assert all(step['with']['persist-credentials'] is False for step in checkouts)


def resolve(template, context):
    return re.sub(r'\$\{\{\s*([^}\s]+)\s*\}\}', lambda match: context[match.group(1)], template)
