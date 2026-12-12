"""Synthetic fixed-target creation and cleanup checks."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import unittest
from unittest import mock
import urllib.error

from enforcement import browser_vm_create as creator
from enforcement import browser_vm_create_gate as gate
from enforcement import creation_scope_probe as proof
from enforcement import hosted_publisher as host


def repo(ident=42, private=True):
    return {"id": ident, "name": "browser-vm", "full_name": creator.TARGET,
            "private": private, "visibility": "private" if private else "public",
            "owner": {"login": creator.ORG, "type": "Organization"}}


class Transport:
    def __init__(self, *, existing=False, selection="all", grant=None,
                 created=None, readback=None, create_error=None, revoke_error=False):
        self.calls = []
        self.existing, self.selection = existing, selection
        self.grant = grant
        self.created, self.readback = created, readback
        self.create_error, self.revoke_error = create_error, revoke_error

    def __call__(self, method, path, bearer, payload=None):
        self.calls.append((method, path, payload))
        if method == "GET" and path == "/app":
            return 200, {"id": proof.APP_ID, "slug": proof.APP_SLUG,
                         "client_id": proof.APP_CLIENT_ID}
        if method == "GET" and path == "/orgs/ctrl-alt-keith/installation":
            return 200, {"id": 9, "app_id": proof.APP_ID, "app_slug": proof.APP_SLUG,
                         "suspended_at": None, "target_type": "Organization",
                         "repository_selection": self.selection,
                         "account": {"login": creator.ORG, "type": "Organization"},
                         "permissions": {"repository_creation": "write"}}
        if method == "POST" and path.endswith("/access_tokens"):
            return 201, self.grant or {
                "token": "synthetic-token",
                "permissions": {"repository_creation": "write", "metadata": "read"},
                "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat()}
        if method == "GET" and path == f"/repos/{creator.TARGET}":
            if len([c for c in self.calls if c[1] == path]) == 1:
                return (200, repo()) if self.existing else (404, {})
            return 200, repo() if self.readback is None else self.readback
        if method == "POST" and path == "/orgs/ctrl-alt-keith/repos":
            if self.create_error:
                raise self.create_error
            return 201, repo() if self.created is None else self.created
        if method == "DELETE" and path == "/installation/token":
            if self.revoke_error:
                raise RuntimeError("synthetic-secret")
            return 204, {}
        raise AssertionError("unreviewed endpoint")


class CreateTests(unittest.TestCase):
    def test_host_rejects_retired_probe_and_checks_create_before_key(self):
        env = {"PUBLISH_MODE": "hosted-create-browser-vm",
               "PUBLISH_REQUEST_JSON": '{"create":"browser-vm","source_run_id":123,"source_comment_id":456}',
               "PUBLISH_LANE": "repo-create-browser-vm",
               "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR_ID": "41898282",
               "GITHUB_ACTOR": "github-actions[bot]",
               "GITHUB_TRIGGERING_ACTOR": "github-actions[bot]"}
        self.assertEqual(host.request_from_env(env, object()), (None, None))
        with self.assertRaisesRegex(host.HostError, "mode invalid"):
            host.request_from_env(dict(env, PUBLISH_MODE="hosted-scope-probe"), object())
        for key, value in (("PUBLISH_LANE", "other"), ("GITHUB_ACTOR_ID", "1"),
                           ("PUBLISH_REQUEST_JSON", '{"create":"other"}')):
            with self.assertRaises(host.HostError):
                host.request_from_env(dict(env, **{key: value}), object())
        sha = "a" * 40
        runtime = dict(env, PATH="/usr/bin", OP_SERVICE_ACCOUNT_TOKEN="synthetic-broker",
                       PUBLISH_APP_KEY_REF="op://synthetic/app-key",
                       PUBLISH_HOST_SHA=sha, PUBLISH_ENGINE_SHA=sha,
                       GITHUB_ACTIONS="true", GITHUB_REPOSITORY=host.HOST_REPOSITORY,
                       GITHUB_REF="refs/heads/main", GITHUB_SHA=sha,
                       GITHUB_RUN_ATTEMPT="1", GITHUB_RUN_ID="789",
                       PUBLISH_SOURCE_RUN_ID="123")
        with mock.patch.object(gate, "verify", side_effect=gate.GateError("synthetic stop")), \
             mock.patch.object(host, "_broker_read") as read:
            with self.assertRaisesRegex(host.HostError, "synthetic stop"):
                host.run(runtime, object(), None, None, create_browser_vm=True)
            read.assert_not_called()
        with mock.patch.object(gate, "verify", return_value={"publisher_run_id": 789}) as verify, \
             mock.patch.object(host, "_broker_read", return_value=b"synthetic-key") as read, \
             mock.patch.object(host, "_app_fingerprint", return_value=host.APP_KEY_FINGERPRINT), \
             mock.patch.object(host, "_app_jwt", return_value="synthetic-jwt"), \
             mock.patch.object(creator, "create", side_effect=lambda jwt, allow_create: (
                 {"result": "private_repository_created"} if allow_create()
                 else (_ for _ in ()).throw(AssertionError("recheck failed")))):
            self.assertEqual(host.run(runtime, object(), None, None,
                                      create_browser_vm=True)["result"],
                             "private_repository_created")
            self.assertEqual(read.call_count, 1)
            self.assertEqual(verify.call_count, 2)

    def test_fixed_private_create_readback_and_revoke(self):
        fake = Transport()
        receipt = creator.create("synthetic-jwt", transport=fake)
        self.assertEqual(receipt["repository_id"], 42)
        self.assertEqual(receipt["private"], True)
        self.assertEqual([c[0] for c in fake.calls],
                         ["GET", "GET", "POST", "GET", "POST", "GET", "DELETE"])
        self.assertEqual(fake.calls[4], ("POST", "/orgs/ctrl-alt-keith/repos", creator.BODY))
        self.assertNotIn("synthetic-token", str(receipt))

    def test_preflight_and_scope_fail_before_create(self):
        for fake in (Transport(existing=True), Transport(selection="selected"),
                     Transport(grant={"token": "synthetic-token",
                                      "permissions": {"administration": "write"},
                                      "expires_at": (datetime.now(timezone.utc) +
                                                     timedelta(minutes=20)).isoformat()})):
            with self.subTest(fake=fake):
                with self.assertRaises(creator.CreateError):
                    creator.create("synthetic-jwt", transport=fake)
                self.assertFalse(any(c[1] == "/orgs/ctrl-alt-keith/repos" for c in fake.calls))
        fake = Transport()
        with self.assertRaisesRegex(creator.CreateError, "authorization"):
            creator.create("synthetic-jwt", transport=fake, allow_create=lambda: False)
        self.assertEqual([c[0] for c in fake.calls],
                         ["GET", "GET", "POST", "GET", "DELETE"])

    def test_uncertain_create_or_readback_never_retries_and_revokes(self):
        for fake in (Transport(create_error=RuntimeError("synthetic-secret")),
                     Transport(created=repo(private=False)),
                     Transport(readback=repo(ident=43))):
            with self.subTest(fake=fake):
                with self.assertRaisesRegex(creator.CreateError, "uncertain") as caught:
                    creator.create("synthetic-jwt", transport=fake)
                self.assertNotIn("synthetic-secret", str(caught.exception))
                self.assertEqual(sum(c[1] == "/orgs/ctrl-alt-keith/repos" for c in fake.calls), 1)
                self.assertEqual(fake.calls[-1][0], "DELETE")
        fake = Transport(revoke_error=True)
        with self.assertRaisesRegex(creator.CreateError, "revocation uncertain"):
            creator.create("synthetic-jwt", transport=fake)

    def test_api_allowlist_rejects_other_mutations(self):
        for method, path, body in (("POST", "/orgs/ctrl-alt-keith/repos",
                                   {"name": "other", "private": True}),
                                  ("POST", "/orgs/ctrl-alt-keith/repos",
                                   {"name": "browser-vm"}),
                                  ("DELETE", f"/repos/{creator.TARGET}", None)):
            with self.assertRaisesRegex(creator.CreateError, "outside fixed"):
                creator._allowed(method, path, body)

    def test_mint_http_error_returns_token_for_revocation(self):
        class Opener:
            def open(self, request, timeout):
                body = json.dumps({"token": "synthetic-token"}).encode()
                raise urllib.error.HTTPError("synthetic", 422, "", {}, BytesIO(body))
        with mock.patch.object(creator.urllib.request, "build_opener", return_value=Opener()):
            with self.assertRaises(proof.MintUncertain) as caught:
                creator.api("POST", "/app/installations/9/access_tokens",
                            "synthetic-jwt", {"permissions": proof.REQUESTED})
        self.assertEqual(caught.exception.token, "synthetic-token")
        fake = Transport()
        def transport(method, path, bearer, payload=None):
            if method == "POST" and path.endswith("/access_tokens"):
                fake.calls.append((method, path, payload))
                raise proof.MintUncertain("synthetic-token")
            return fake(method, path, bearer, payload)
        with self.assertRaisesRegex(creator.CreateError, "issuance uncertain"):
            creator.create("synthetic-jwt", transport=transport)
        self.assertEqual(fake.calls[-1][0], "DELETE")


if __name__ == "__main__":
    unittest.main()
