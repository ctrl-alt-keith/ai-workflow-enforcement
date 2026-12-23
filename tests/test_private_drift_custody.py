"""Run the actual pre-auth/retention shell with synthetic provider responses."""
from pathlib import Path
import os
import subprocess
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / '.github/workflows/private-workflow-drift-audit.yml').read_text()
PRIVATE_MARKER = 'example/synthetic-private-canary-9c74'
PRIVATE_HOST = 'true\tprivate\t123\t456'


def script(step):
    block = WORKFLOW.split(f'        id: {step}\n', 1)[1]
    return textwrap.dedent(block.split('        run: |\n', 1)[1].split('\n      - name:', 1)[0])


class PrivateCustodyTests(unittest.TestCase):
    def run_guard(self, response, *, status='0', pin='a' * 40, step='private_host', event='workflow_dispatch', owner='ctrl-alt-keith', ref='refs/heads/main', overrides=None):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            gh = root / 'gh'
            gh.write_text('#!/bin/bash\nprintf called > "$CALL_MARKER"\n'
                          'printf "%s\\n" "$FIXTURE_RESPONSE"\n'
                          'printf "%s\\n" "$PRIVATE_MARKER" >&2\n'
                          'exit "$FIXTURE_STATUS"\n')
            gh.chmod(0o700)
            env = {'PATH': d + os.pathsep + os.environ['PATH'],
                   'GITHUB_REPOSITORY': 'ctrl-alt-keith/fake-host', 'ENGINE_SHA': pin,
                   'GITHUB_REPOSITORY_ID': '123', 'CALLER_REPOSITORY_ID': '123',
                   'GITHUB_REPOSITORY_OWNER_ID': '456', 'CALLER_OWNER_ID': '456',
                   'GITHUB_WORKFLOW_REF': 'ctrl-alt-keith/fake-host/.github/workflows/workflow-drift-audit.yml@refs/heads/main',
                   'GITHUB_SERVER_URL': 'https://github.com', 'GITHUB_API_URL': 'https://api.github.com',
                   'GITHUB_RUN_ATTEMPT': '1',
                   'GITHUB_EVENT_NAME': event, 'GITHUB_REPOSITORY_OWNER': owner, 'GITHUB_REF': ref,
                   'FIXTURE_RESPONSE': response, 'FIXTURE_STATUS': status,
                   'PRIVATE_MARKER': PRIVATE_MARKER,
                   'GITHUB_STEP_SUMMARY': str(root / 'summary.md'),
                   'GITHUB_OUTPUT': str(root / 'output.txt'),
                   'EVIDENCE_DIR': str(root / 'artifacts'),
                   'CALL_MARKER': str(root / 'called')}
            env.update(overrides or {})
            result = subprocess.run(['bash', '--noprofile', '--norc', '-c', script(step)],
                                    env=env, text=True, capture_output=True)
            self.assertNotIn(PRIVATE_MARKER, result.stdout + result.stderr)
            # The actual pre-auth script emits no summary/output/artifact on
            # either acceptance or rejection. Hosted conditional evaluation and
            # artifact ACLs still require later provider qualification.
            for path in ['summary.md', 'output.txt', 'artifacts']:
                self.assertFalse((root / path).exists())
            return result.returncode, (root / 'called').exists()

    def test_private_positive_and_public_missing_malformed_unavailable_fail_closed(self):
        self.assertEqual((0, True), self.run_guard(PRIVATE_HOST))
        for response, status in [('false', '0'), ('', '0'), ('TRUE', '0'),
                                 (PRIVATE_MARKER, '0'), ('true', '1')]:
            with self.subTest(response=response, status=status):
                self.assertNotEqual(0, self.run_guard(response, status=status)[0])

    def test_only_first_attempt_manual_and_schedule_contexts_are_admitted_before_provider_read(self):
        self.assertEqual((0, True), self.run_guard(PRIVATE_HOST, event='schedule'))
        status, called = self.run_guard(PRIVATE_HOST, event='schedule', overrides={'GITHUB_RUN_ATTEMPT': '2'})
        self.assertNotEqual(0, status)
        self.assertFalse(called)
        for changes in [{'event': 'push'}, {'event': 'pull_request'}, {'event': 'pull_request_target'},
                        {'event': 'workflow_run'}, {'event': ''}, {'owner': 'example'},
                        {'ref': 'refs/heads/topic'}]:
            status, called = self.run_guard(PRIVATE_HOST, **changes)
            self.assertNotEqual(0, status)
            self.assertFalse(called)
        for name, value in [
            ('GITHUB_REPOSITORY_ID', '999'), ('GITHUB_REPOSITORY_OWNER_ID', '999'),
            ('CALLER_REPOSITORY_ID', ''), ('CALLER_OWNER_ID', '0'),
            ('GITHUB_RUN_ATTEMPT', '2'), ('GITHUB_SERVER_URL', 'https://example.invalid'),
            ('GITHUB_API_URL', 'https://example.invalid'),
            ('GITHUB_WORKFLOW_REF', 'ctrl-alt-keith/another/.github/workflows/workflow-drift-audit.yml@refs/heads/main'),
            ('GITHUB_WORKFLOW_REF', 'ctrl-alt-keith/fake-host/.github/workflows/other.yml@refs/heads/main'),
        ]:
            with self.subTest(name=name, value=value):
                status, called = self.run_guard(PRIVATE_HOST, overrides={name: value})
                self.assertNotEqual(0, status)
                self.assertFalse(called)

    def test_provider_identity_mismatch_fails_without_echoing_metadata(self):
        for response in ['true\tprivate\t999\t456', 'true\tprivate\t123\t999',
                         'false\tpublic\t123\t456', 'true\tinternal\t123\t456']:
            self.assertNotEqual(0, self.run_guard(response)[0])

    def test_invalid_pin_stops_before_any_provider_read(self):
        for pin in ['main', '0' * 40, 'a' * 39, 'a' * 41, 'a' * 40 + '\n']:
            status, called = self.run_guard(PRIVATE_HOST, pin=pin)
            self.assertNotEqual(0, status)
            self.assertFalse(called)

    def test_retention_rechecks_current_private_state(self):
        self.assertEqual((0, True), self.run_guard('true', step='private_retention'))
        self.assertNotEqual(0, self.run_guard('false', step='private_retention')[0])

    def test_workflow_wiring_keeps_private_guard_before_auth_and_upload(self):
        self.assertLess(WORKFLOW.index('id: private_host'), WORKFLOW.index('id: app_auth'))
        self.assertNotIn("github.event.repository.private", WORKFLOW)
        checkout = WORKFLOW.split('        id: checkout\n', 1)[1].split('\n      - name:', 1)[0]
        self.assertIn("if: steps.private_host.outcome == 'success'", checkout)
        upload = WORKFLOW.split('        id: upload\n', 1)[1].split('\n      - name:', 1)[0]
        self.assertIn("steps.private_retention.outcome == 'success'", upload)
        self.assertFalse((ROOT / '.github/workflows/workflow-drift-audit.yml').exists())
        self.assertNotIn('secrets: inherit', WORKFLOW)
        self.assertNotIn('workflow_dispatch:', WORKFLOW)
        self.assertNotIn('workflow_run:', WORKFLOW)
        self.assertNotIn('repository_dispatch:', WORKFLOW)
        self.assertNotIn('outputs:', WORKFLOW)
        for public_sink in ['gh issue', 'gh pr comment', 'gh api --method', 'repository_dispatch']:
            self.assertNotIn(public_sink, WORKFLOW)

    def test_private_metadata_separates_caller_and_engine_identity(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            env = {'PATH': os.environ['PATH'], 'RUNNER_TEMP': d,
                   'GITHUB_ENV': str(root / 'env'),
                   'GITHUB_REPOSITORY': 'ctrl-alt-keith/fake-host',
                   'GITHUB_SERVER_URL': 'https://github.com', 'GITHUB_RUN_ID': '1',
                   'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_SHA': 'b' * 40,
                   'GITHUB_WORKFLOW_REF': 'ctrl-alt-keith/fake-host/.github/workflows/workflow-drift-audit.yml@refs/heads/main',
                   'GITHUB_WORKFLOW_SHA': 'b' * 40, 'ENGINE_SHA': 'a' * 40,
                   'HOSTED_RUNNER_NAME': 'synthetic', 'HOSTED_RUNNER_OS': 'Linux',
                   'HOSTED_RUNNER_ARCH': 'X64', 'SCAN_COMMAND': 'make workflow-drift-audit',
                   'CANONICAL_COMMAND': 'make check'}
            result = subprocess.run(['bash', '--noprofile', '--norc', '-c', script('initialize')],
                                    env=env, text=True, capture_output=True)
            self.assertEqual(0, result.returncode, result.stderr)
            data = (root / 'workflow-drift-audit-evidence/run-metadata.txt').read_text()
            self.assertIn('caller_sha=' + 'b' * 40, data)
            self.assertIn('engine_sha=' + 'a' * 40, data)
            self.assertIn('caller_workflow_ref=' + env['GITHUB_WORKFLOW_REF'], data)
            self.assertIn('declared_reusable_workflow_ref=', data)
            self.assertNotIn('requested_sha=', data)

    def test_unexpected_app_cannot_begin_inventory(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            gh = root / 'gh'
            gh.write_text('#!/bin/sh\ntouch "$CALLED"\n')
            gh.chmod(0o700)
            env = {'PATH': d + os.pathsep + os.environ['PATH'], 'CALLED': str(root / 'called'),
                   'APP_SLUG': 'unexpected-app', 'INSTALLATION_ID': '123'}
            result = subprocess.run(['bash', '--noprofile', '--norc', '-c', script('inventory')],
                                    env=env, text=True, capture_output=True)
            self.assertNotEqual(0, result.returncode)
            self.assertFalse((root / 'called').exists())

    def test_collection_steps_cannot_run_after_public_guard_failure(self):
        # Inspect the actual Actions dependency chain; executing the shell guards
        # above is not a hosted Actions scheduler or policy qualification.
        for step, predecessor in [('checkout', 'private_host'), ('verify_sha', 'checkout'),
                                  ('setup_python', 'verify_sha'), ('dependencies', 'setup_python'),
                                  ('app_auth', 'dependencies'), ('inventory', 'app_auth'),
                                  ('hydrate', 'inventory'), ('drift', 'hydrate')]:
            block = WORKFLOW.split(f'        id: {step}\n', 1)[1].split('\n      - name:', 1)[0]
            self.assertIn(f"if: steps.{predecessor}.outcome == 'success'", block)
        for step in ['initialize', 'classify', 'private_retention']:
            block = WORKFLOW.split(f'        id: {step}\n', 1)[1].split('\n      - name:', 1)[0]
            self.assertIn("steps.private_host.outcome == 'success'", block)

    def test_failed_auth_is_unqualified_and_raw_fixture_stays_in_private_evidence(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            evidence = root / 'private-artifact'
            evidence.mkdir()
            (evidence / 'workflow-drift-audit.stderr').write_text(PRIVATE_MARKER)
            env = {'PATH': os.environ['PATH'], 'EVIDENCE_DIR': str(evidence),
                   'GITHUB_STEP_SUMMARY': str(root / 'private-summary.md'),
                   'GITHUB_OUTPUT': str(root / 'output.txt'),
                   'GITHUB_REPOSITORY': 'ctrl-alt-keith/fake-host',
                   'GITHUB_SERVER_URL': 'https://github.com', 'GITHUB_RUN_ID': '1',
                   'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_SHA': 'b' * 40,
                   'HOSTED_RUNNER_NAME': 'synthetic', 'HOSTED_RUNNER_OS': 'Linux',
                   'HOSTED_RUNNER_ARCH': 'X64', 'SCAN_COMMAND': 'make workflow-drift-audit',
                   'CANONICAL_COMMAND': 'make check'}
            for step in ['CHECKOUT', 'VERIFY_SHA', 'SETUP_PYTHON', 'DEPENDENCIES',
                         'CANONICAL', 'REPOSITORY_STATE']:
                env[step + '_OUTCOME'] = 'success'
            env.update(APP_AUTH_OUTCOME='failure', INVENTORY_OUTCOME='skipped',
                       HYDRATE_OUTCOME='skipped', DRIFT_OUTCOME='skipped')
            result = subprocess.run(['bash', '--noprofile', '--norc', '-c', script('classify')],
                                    env=env, text=True, capture_output=True)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual('Unable to verify\n', (evidence / 'classification.txt').read_text())
            self.assertNotIn(PRIVATE_MARKER, result.stdout + result.stderr
                             + (root / 'private-summary.md').read_text()
                             + (root / 'output.txt').read_text())
            self.assertEqual(PRIVATE_MARKER, (evidence / 'workflow-drift-audit.stderr').read_text())
            # No public report/comment path exists; raw evidence is intentionally
            # retained privately. Provider ACL/visibility remains a live gap.



if __name__ == '__main__':
    unittest.main()
