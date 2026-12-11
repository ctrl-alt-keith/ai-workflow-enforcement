"""Synthetic pre-key identity and one-attempt gate checks."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
from unittest import TestCase

from enforcement import creation_scope_gate as gate


class GateTests(TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.sha = "a" * 40
        self.source_bytes = b"synthetic reviewed source workflow"
        self.authorization = gate.Authorization(
            "CAK-424/synthetic-owner-approval",
            hashlib.sha256(self.source_bytes).hexdigest(),
            (self.now - timedelta(minutes=5)).isoformat(),
            (self.now + timedelta(minutes=30)).isoformat())
        self.env = {
            "GITHUB_SHA": self.sha, "GITHUB_RUN_ID": "456",
            "GITHUB_RUN_ATTEMPT": "1", "GITHUB_TOKEN": "synthetic-actions-token",
            "GITHUB_ACTOR": "github-actions[bot]", "GITHUB_ACTOR_ID": str(gate.BOT_ID),
            "GITHUB_TRIGGERING_ACTOR": "github-actions[bot]",
            "PUBLISH_SOURCE_RUN_ID": "123",
            "PUBLISH_REQUEST_JSON": json.dumps({
                "scope_probe": "repository_creation_only", "source_run_id": 123,
                "source_comment_id": 789}),
        }
        self.source = {
            "id": 123, "event": "issue_comment", "head_sha": self.sha,
            "head_branch": "main", "run_attempt": 1, "status": "completed",
            "conclusion": "success", "display_title": gate.SOURCE_RUN_NAME + "789",
            "created_at": (self.now - timedelta(minutes=1)).isoformat(),
            "path": ".github/workflows/cak424-dispatch-proof.yml@refs/heads/main",
            "repository": {"full_name": gate.REPOSITORY},
            "actor": {"id": gate.OWNER_ID, "login": "keith-minnig"},
            "triggering_actor": {"id": gate.OWNER_ID, "login": "keith-minnig"},
        }
        self.jobs = {"total_count": 2, "jobs": [
            {"run_id": 123, "head_sha": self.sha, "name": gate.SOURCE_JOB,
             "conclusion": "success", "steps": [
                 {"name": gate.SOURCE_STEP, "conclusion": "success"}]},
            {"run_id": 123, "head_sha": self.sha, "name": "dispatch_receipt",
             "conclusion": "skipped", "steps": []},
        ]}
        self.contents = {"encoding": "base64", "content":
                         base64.b64encode(self.source_bytes).decode()}
        self.current = {
            "id": 456, "event": "workflow_dispatch", "head_sha": self.sha,
            "head_branch": "main", "run_attempt": 1, "status": "in_progress",
            "display_title": gate.SCOPE_RUN_NAME + "123",
            "path": ".github/workflows/pr-publisher.yml@refs/heads/main",
            "created_at": (self.now - timedelta(seconds=30)).isoformat(),
            "actor": {"id": gate.BOT_ID, "login": "github-actions[bot]"},
            "triggering_actor": {"id": gate.BOT_ID, "login": "github-actions[bot]"},
        }
        self.history = {"total_count": 1, "workflow_runs": [
            {"id": 456, "display_title": gate.SCOPE_RUN_NAME + "123",
             "event": "workflow_dispatch", "head_sha": self.sha,
             "run_attempt": 1}]}
        self.calls = []

    def get(self, path, token):
        self.assertEqual(token, "synthetic-actions-token")
        self.calls.append(path)
        if "/actions/runs/123/jobs?" in path:
            return self.jobs
        if "/actions/runs/123" in path:
            return self.source
        if "/actions/runs/456" in path:
            return self.current
        if "/contents/" in path:
            return self.contents
        if "/actions/workflows/pr-publisher.yml/runs" in path:
            return self.history
        raise AssertionError("unreviewed endpoint")

    def verify(self, env=None, authorization=None):
        return gate.verify(self.env if env is None else env,
                           self.authorization if authorization is None else authorization,
                           get=self.get, now=self.now)

    def test_one_exact_successful_source_and_current_attempt(self):
        self.assertEqual(self.verify(), {
            "source_run_id": 123, "source_comment_id": 789,
            "publisher_run_id": 456, "approval": self.authorization.decision_id})
        self.assertEqual(len(self.calls), 5)
        self.assertTrue(self.calls[-1].endswith("/pr-publisher.yml/runs?per_page=100"))

    def test_expiry_during_inventory_stops_before_key(self):
        near_expiry = gate.Authorization(
            self.authorization.decision_id,
            self.authorization.source_workflow_sha256,
            (self.now - timedelta(minutes=5)).isoformat(),
            (self.now + timedelta(seconds=1)).isoformat())
        with self.assertRaisesRegex(gate.GateError, "authorization absent or expired"):
            gate.verify(self.env, near_expiry, get=self.get, now=self.now,
                        clock=lambda: self.now + timedelta(seconds=2))

    def test_missing_or_expired_approval_stops_without_read(self):
        for authorization in (None, "CAK-424/false", gate.Authorization(
                self.authorization.decision_id, self.authorization.source_workflow_sha256,
                (self.now - timedelta(hours=2)).isoformat(),
                (self.now - timedelta(seconds=1)).isoformat()), gate.Authorization(
                    self.authorization.decision_id,
                    self.authorization.source_workflow_sha256,
                    (self.now - timedelta(days=1)).isoformat(),
                    (self.now + timedelta(days=2)).isoformat())):
            with self.subTest(authorization=authorization):
                with self.assertRaisesRegex(gate.GateError, "authorization"):
                    gate.verify(self.env, authorization, get=self.get, now=self.now)
                self.assertEqual(self.calls, [])

    def test_bot_and_request_are_transport_not_approval(self):
        for change in ({"GITHUB_ACTOR": "keith-minnig"},
                       {"GITHUB_ACTOR_ID": "1915588"},
                       {"GITHUB_RUN_ATTEMPT": "2"},
                       {"PUBLISH_SOURCE_RUN_ID": "124"},
                       {"PUBLISH_REQUEST_JSON": json.dumps({
                           "scope_probe": "repository_creation_only",
                           "source_run_id": 123, "source_comment_id": 789,
                           "approval": "forged"})}):
            with self.subTest(change=change):
                with self.assertRaises(gate.GateError):
                    self.verify(env=dict(self.env, **change))
                self.assertEqual(self.calls, [])

    def test_source_identity_and_reviewed_code_mismatch_stop(self):
        original = self.source
        for change in ({"actor": {"id": gate.BOT_ID, "login": "github-actions[bot]"}},
                       {"event": "workflow_dispatch"}, {"run_attempt": 2},
                       {"conclusion": "failure"},
                       {"display_title": gate.SOURCE_RUN_NAME + "790"},
                       {"head_sha": "b" * 40},
                       {"path": ".github/workflows/pr-publisher.yml@refs/heads/main"}):
            with self.subTest(change=change):
                self.source = dict(original, **change)
                with self.assertRaisesRegex(gate.GateError, "source workflow run"):
                    self.verify()
                self.calls.clear()
        self.source = original
        self.contents = {"encoding": "base64", "content": base64.b64encode(b"drift").decode()}
        with self.assertRaisesRegex(gate.GateError, "revision differs"):
            self.verify()

    def test_source_completion_waits_boundedly_and_old_source_stops(self):
        calls = []
        original = self.source
        self.source = dict(original, status="in_progress", conclusion=None)
        def get(path, token):
            if path.endswith("/actions/runs/123") and not calls:
                calls.append(path)
                return self.source
            self.source = original
            return self.get(path, token)
        receipt = gate.verify(self.env, self.authorization, get=get, now=self.now,
                              wait=lambda seconds: self.assertEqual(seconds, 2))
        self.assertEqual(receipt["source_run_id"], 123)
        self.source = dict(original, created_at=(self.now - timedelta(hours=1)).isoformat())
        with self.assertRaisesRegex(gate.GateError, "outside approval window"):
            self.verify()

    def test_current_run_must_bind_source_id_and_bot(self):
        original = self.current
        for change in ({"display_title": gate.SCOPE_RUN_NAME + "999"},
                       {"actor": {"id": gate.OWNER_ID, "login": "keith-minnig"}},
                       {"status": "completed", "conclusion": "cancelled"},
                       {"head_sha": "b" * 40},
                       {"created_at": (self.now - timedelta(minutes=3)).isoformat()}):
            with self.subTest(change=change):
                self.current = dict(original, **change)
                with self.assertRaisesRegex(gate.GateError, "publisher run identity"):
                    self.verify()
        self.current = original

    def test_missing_job_or_replay_or_incomplete_history_stop(self):
        original_jobs, original_history = self.jobs, self.history
        self.jobs = {"total_count": 2, "jobs": original_jobs["jobs"][:1]}
        with self.assertRaisesRegex(gate.GateError, "job inventory"):
            self.verify()
        self.jobs = original_jobs
        for history in ({"total_count": 2, "workflow_runs": [
                *original_history["workflow_runs"],
                {"id": 455, "display_title": gate.SCOPE_RUN_NAME + "999"}]},
                {"total_count": 2, "workflow_runs": original_history["workflow_runs"]},
                {"total_count": 101, "workflow_runs": original_history["workflow_runs"]}):
            with self.subTest(history=history):
                self.history = history
                with self.assertRaises(gate.GateError):
                    self.verify()

    def test_get_allowlist_rejects_any_write_or_broad_read(self):
        for path in ("/orgs/ctrl-alt-keith/repos",
                     "/repos/ctrl-alt-keith/other/actions/runs/1",
                     "/repos/ctrl-alt-keith/secrets-lifecycle/actions/workflows/other.yml/runs?per_page=100"):
            with self.assertRaisesRegex(gate.GateError, "outside gate allowlist"):
                gate.github_get(path, "synthetic-actions-token")


if __name__ == "__main__":
    import unittest
    unittest.main()
