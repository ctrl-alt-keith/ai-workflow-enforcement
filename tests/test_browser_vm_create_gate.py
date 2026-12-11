"""Synthetic pre-key request, source, and replay gate checks."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import unittest

from enforcement import browser_vm_create_gate as gate


class GateTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime.now(timezone.utc)
        self.sha = "a" * 40
        self.source_bytes = b"synthetic approved source"
        self.approval = gate.Authorization("CAK-424/synthetic-create-decision",
                                           hashlib.sha256(self.source_bytes).hexdigest())
        self.env = {"GITHUB_SHA": self.sha, "GITHUB_RUN_ID": "456",
                    "GITHUB_RUN_ATTEMPT": "1", "GITHUB_TOKEN": "synthetic-actions-token",
                    "GITHUB_ACTOR": "github-actions[bot]", "GITHUB_ACTOR_ID": str(gate.BOT_ID),
                    "GITHUB_TRIGGERING_ACTOR": "github-actions[bot]",
                    "PUBLISH_SOURCE_RUN_ID": "123", "PUBLISH_REQUEST_JSON": json.dumps({
                        "create": "browser-vm", "source_run_id": 123,
                        "source_comment_id": 789})}
        self.source = {"id": 123, "event": "issue_comment", "head_sha": self.sha,
                       "head_branch": "main", "run_attempt": 1, "status": "completed",
                       "conclusion": "success", "display_title": gate.SOURCE_RUN_NAME + "789",
                       "created_at": (self.now - timedelta(minutes=1)).isoformat(),
                       "path": ".github/workflows/cak424-create-bridge.yml@refs/heads/main",
                       "repository": {"full_name": gate.HOST},
                       "actor": {"id": gate.OWNER_ID, "login": "keith-minnig"},
                       "triggering_actor": {"id": gate.OWNER_ID, "login": "keith-minnig"}}
        self.jobs = {"total_count": 1, "jobs": [{
            "run_id": 123, "head_sha": self.sha, "name": "create_dispatch",
            "conclusion": "success", "steps": [{
                "name": "Dispatch fixed browser-vm create", "conclusion": "success"}]}]}
        self.contents = {"encoding": "base64", "content": base64.b64encode(
            self.source_bytes).decode()}
        self.comment = {"id": 789, "body": gate.COMMAND,
                        "issue_url": f"{gate.API}/repos/{gate.HOST}/issues/67",
                        "created_at": self.now.isoformat(), "updated_at": self.now.isoformat(),
                        "user": {"id": gate.OWNER_ID, "login": "keith-minnig"}}
        self.current = {"id": 456, "event": "workflow_dispatch", "head_sha": self.sha,
                        "head_branch": "main", "run_attempt": 1, "status": "in_progress",
                        "display_title": gate.CREATE_RUN_NAME + "123",
                        "path": ".github/workflows/pr-publisher.yml@refs/heads/main",
                        "created_at": (self.now - timedelta(seconds=30)).isoformat(),
                        "actor": {"id": gate.BOT_ID, "login": "github-actions[bot]"},
                        "triggering_actor": {"id": gate.BOT_ID, "login": "github-actions[bot]"}}
        self.history = {"total_count": 2, "workflow_runs": [
            {"id": 456, "event": "workflow_dispatch", "head_sha": self.sha,
             "run_attempt": 1, "display_title": gate.CREATE_RUN_NAME + "123"},
            {"id": 455, "event": "workflow_dispatch", "head_sha": self.sha,
             "run_attempt": 1, "display_title": "CAK-424 repository scope proof 111"}]}
        self.calls = []

    def get(self, path, token):
        self.assertEqual(token, "synthetic-actions-token")
        self.calls.append(path)
        if path.endswith("/runs/123/jobs?per_page=100"):
            return self.jobs
        if path.endswith("/runs/123"):
            return self.source
        if path.endswith("/runs/456"):
            return self.current
        if "/contents/" in path:
            return self.contents
        if path.endswith("/issues/comments/789"):
            return self.comment
        if path.endswith("/issues/67/comments?per_page=100"):
            return [self.comment]
        if path.endswith("/pr-publisher.yml/runs?per_page=100"):
            return self.history
        raise AssertionError("unreviewed endpoint")

    def verify(self, **changes):
        return gate.verify(changes.get("env", self.env),
                           changes.get("approval", self.approval),
                           get=self.get, now=self.now)

    def test_exact_source_and_prior_probe_is_not_a_create_attempt(self):
        receipt = self.verify()
        self.assertEqual(receipt["source_comment_id"], 789)
        self.assertEqual(receipt["publisher_run_id"], 456)

    def test_comment_or_source_drift_and_replay_stop(self):
        original = self.comment
        for item in (dict(original, body="edited"), dict(original, updated_at="later")):
            self.comment = item
            with self.assertRaises(gate.GateError):
                self.verify()
        self.comment = original
        original = self.history
        self.history = {"total_count": 3, "workflow_runs": [
            *original["workflow_runs"], {"id": 400, "display_title": gate.CREATE_RUN_NAME + "old"}]}
        with self.assertRaisesRegex(gate.GateError, "already attempted"):
            self.verify()
        self.history = original
        self.contents = {"encoding": "base64", "content": base64.b64encode(b"drift").decode()}
        with self.assertRaisesRegex(gate.GateError, "revision differs"):
            self.verify()

    def test_transport_is_not_approval_and_no_arbitrary_request(self):
        for document in (None, gate.Authorization("bad", self.approval.source_workflow_sha256),
                         gate.Authorization(self.approval.decision_id,
                                            self.approval.source_workflow_sha256, "other")):
            with self.assertRaisesRegex(gate.GateError, "authorization"):
                self.verify(approval=document)
        for change in ({"GITHUB_ACTOR_ID": "1"}, {"GITHUB_RUN_ATTEMPT": "2"},
                       {"PUBLISH_REQUEST_JSON": json.dumps({"create": "other",
                           "source_run_id": 123, "source_comment_id": 789})}):
            with self.assertRaises(gate.GateError):
                self.verify(env=dict(self.env, **change))
        for path in ("/orgs/ctrl-alt-keith/repos",
                     "/repos/ctrl-alt-keith/other/actions/runs/1"):
            with self.assertRaisesRegex(gate.GateError, "outside create gate"):
                gate.github_get(path, "synthetic-actions-token")


if __name__ == "__main__":
    unittest.main()
