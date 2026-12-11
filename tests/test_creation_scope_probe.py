"""Synthetic acceptance for the publisher's one mint-and-revoke proof."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from unittest import TestCase, mock
import urllib.error

from enforcement import creation_scope_gate as gate
from enforcement import creation_scope_probe as proof
from enforcement import hosted_publisher as host


def expiry():
    return (datetime.now(timezone.utc) + timedelta(minutes=20)).isoformat()


class FakeTransport:
    def __init__(self, *, permissions=None, mint_error=None, revoke_error=False,
                 token="synthetic-token",
                 installation_grant="write", app_id=proof.APP_ID):
        self.calls = []
        self.permissions = ({"repository_creation": "write", "metadata": "read"}
                            if permissions is None else permissions)
        self.mint_error = mint_error
        self.revoke_error = revoke_error
        self.token = token
        self.installation_grant = installation_grant
        self.app_id = app_id

    def __call__(self, method, path, bearer, payload=None):
        if bearer != (self.token if method == "DELETE" else "synthetic-jwt"):
            raise AssertionError("wrong proof bearer")
        self.calls.append((method, path, payload))
        if method == "GET" and path == "/app":
            return {"id": self.app_id, "slug": proof.APP_SLUG,
                    "client_id": proof.APP_CLIENT_ID}
        if method == "GET" and path == "/orgs/ctrl-alt-keith/installation":
            return {"id": 42, "app_id": proof.APP_ID, "app_slug": proof.APP_SLUG,
                    "suspended_at": None, "target_type": "Organization",
                    "account": {"login": proof.ORG, "type": "Organization"},
                    "permissions": {"repository_creation": self.installation_grant,
                                    "contents": "write"}}
        if method == "POST" and path == "/app/installations/42/access_tokens":
            if self.mint_error is not None:
                raise self.mint_error
            return {"token": self.token, "permissions": self.permissions,
                    "expires_at": expiry()}
        if method == "DELETE" and path == "/installation/token":
            if self.revoke_error:
                raise ValueError("synthetic-token")
            return {}
        raise AssertionError("unreviewed endpoint")


class ScopeProofTests(TestCase):
    def test_app_identity_pin_and_expiry_boundaries(self):
        self.assertEqual(proof.APP_CLIENT_ID, host.APP_CLIENT_ID)
        self.assertTrue(proof.valid_expiry(expiry()))
        for value in ("garbage", "2020-01-01T00:00:00Z",
                      (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
                      datetime.now().isoformat()):
            self.assertFalse(proof.valid_expiry(value))

    def test_exact_mint_and_revoke_with_no_create_endpoint(self):
        fake = FakeTransport()
        result = proof.prove("synthetic-jwt", transport=fake)
        self.assertEqual(result["result"], "narrow_token_minted_and_revoked")
        self.assertEqual(fake.calls[2], ("POST", "/app/installations/42/access_tokens",
                                         {"permissions": {"repository_creation": "write"}}))
        self.assertEqual(fake.calls[-1][:2], ("DELETE", "/installation/token"))
        self.assertNotIn("synthetic-token", str(result))
        for method, path, _ in fake.calls:
            self.assertNotIn("/repos", path)

    def test_expired_after_identity_reads_never_mints(self):
        fake = FakeTransport()
        with self.assertRaisesRegex(proof.ProbeError, "authorization absent or expired"):
            proof.prove("synthetic-jwt", transport=fake, allow_mint=lambda: False)
        self.assertEqual([call[0] for call in fake.calls], ["GET", "GET"])

    def test_invalid_scope_and_explicit_rejection_revoke_returned_token(self):
        for permissions in ({}, {"metadata": "read"},
                            {"repository_creation": "read"},
                            {"repository_creation": "write", "administration": "write"},
                            {"repository_creation": "write", "metadata": "write"}):
            with self.subTest(permissions=permissions):
                fake = FakeTransport(permissions=permissions)
                with self.assertRaisesRegex(proof.ProbeError, "permission or expiry"):
                    proof.prove("synthetic-jwt", transport=fake)
                self.assertEqual(fake.calls[-1][:2], ("DELETE", "/installation/token"))
        fake = FakeTransport(mint_error=proof.MintUncertain("synthetic-token"))
        with self.assertRaisesRegex(proof.ProbeError, "returned token revoked"):
            proof.prove("synthetic-jwt", transport=fake)
        self.assertEqual(fake.calls[-1][:2], ("DELETE", "/installation/token"))

    def test_unknown_mint_and_failed_revoke_stop_without_retry_or_leak(self):
        for error in (proof.MintUncertain(), ValueError("synthetic-secret")):
            fake = FakeTransport(mint_error=error)
            with self.assertRaises(proof.ProbeError) as captured:
                proof.prove("synthetic-jwt", transport=fake)
            self.assertIn("uncertain", str(captured.exception))
            self.assertNotIn("synthetic-secret", str(captured.exception))
            self.assertEqual([c[0] for c in fake.calls], ["GET", "GET", "POST"])
        fake = FakeTransport(revoke_error=True)
        with self.assertRaisesRegex(proof.ProbeError, "revocation uncertain"):
            proof.prove("synthetic-jwt", transport=fake)
        self.assertEqual([c[0] for c in fake.calls], ["GET", "GET", "POST", "DELETE"])
        for token in ("line\r\ninjection", "with space", ""):
            fake = FakeTransport(token=token)
            with self.assertRaisesRegex(proof.ProbeError, "cannot be safely revoked"):
                proof.prove("synthetic-jwt", transport=fake)
            self.assertEqual([c[0] for c in fake.calls], ["GET", "GET", "POST"])

    def test_identity_and_allowlist_stop_before_mint_or_create(self):
        for fake in (FakeTransport(app_id=1), FakeTransport(installation_grant="read")):
            with self.assertRaises(proof.ProbeError):
                proof.prove("synthetic-jwt", transport=fake)
            self.assertEqual([c[0] for c in fake.calls], ["GET"] if fake.app_id == 1
                             else ["GET", "GET"])
        for method, path, payload in (
                ("POST", "/orgs/ctrl-alt-keith/repos", {"name": "browser-vm", "private": True}),
                ("POST", "/app/installations/42/access_tokens", {}),
                ("POST", "/app/installations/42/access_tokens",
                 {"permissions": {"administration": "write"}}),
                ("DELETE", "/repos/ctrl-alt-keith/browser-vm", None)):
            with self.assertRaisesRegex(proof.ProbeError, "outside scope proof allowlist"):
                proof._allowed(method, path, payload)

    def test_http_response_handling_and_revocation_status(self):
        class Response:
            def __init__(self, status, body):
                self.status, self.body = status, body
            def read(self, count):
                return self.body[:count]
            def __enter__(self):
                return self
            def __exit__(self, *_):
                return False
        class Opener:
            def __init__(self, result):
                self.result = result
            def open(self, request, timeout):
                if isinstance(self.result, Exception):
                    raise self.result
                return self.result
        grant = json.dumps({"token": "synthetic-token",
                            "permissions": {"repository_creation": "write"},
                            "expires_at": expiry()}).encode()
        cases = ((Response(201, grant), "success"),
                 (Response(202, grant), "returned"),
                 (urllib.error.HTTPError("synthetic", 422, "", {}, BytesIO(grant)), "returned"),
                 (Response(201, b"{bad"), "unknown"),
                 (Response(201, b"x" * 262145), "unknown"),
                 (OSError("synthetic-secret"), "unknown"))
        for response, expected in cases:
            with self.subTest(expected=expected):
                with mock.patch.object(proof.urllib.request, "build_opener",
                                       return_value=Opener(response)):
                    if expected == "success":
                        self.assertEqual(proof.api("POST", "/app/installations/42/access_tokens",
                                                  "synthetic-jwt", {"permissions": proof.REQUESTED})
                                         ["token"], "synthetic-token")
                    else:
                        with self.assertRaises(proof.MintUncertain) as captured:
                            proof.api("POST", "/app/installations/42/access_tokens",
                                      "synthetic-jwt", {"permissions": proof.REQUESTED})
                        self.assertEqual(captured.exception.token,
                                         "synthetic-token" if expected == "returned" else None)
        for response, valid in ((Response(204, b""), True),
                                (Response(200, b""), False),
                                (Response(204, b"unexpected"), False)):
            with mock.patch.object(proof.urllib.request, "build_opener",
                                   return_value=Opener(response)):
                if valid:
                    self.assertEqual(proof.api("DELETE", "/installation/token",
                                               "synthetic-token"), {})
                else:
                    with self.assertRaises(proof.ProbeError):
                        proof.api("DELETE", "/installation/token", "synthetic-token")

    def test_unexpected_mint_response_with_token_is_revoked_end_to_end(self):
        class Opener:
            def open(self, request, timeout):
                body = json.dumps({"token": "synthetic-token",
                                   "permissions": {"repository_creation": "write"},
                                   "expires_at": expiry()}).encode()
                raise urllib.error.HTTPError("synthetic", 422, "", {}, BytesIO(body))
        fake = FakeTransport()

        def transport(method, path, bearer, payload=None):
            if method == "POST":
                fake.calls.append((method, path, payload))
                return proof.api(method, path, bearer, payload)
            return fake(method, path, bearer, payload)

        with mock.patch.object(proof.urllib.request, "build_opener", return_value=Opener()):
            with self.assertRaisesRegex(proof.ProbeError, "returned token revoked"):
                proof.prove("synthetic-jwt", transport=transport)
        self.assertEqual([c[0] for c in fake.calls], ["GET", "GET", "POST", "DELETE"])

    def test_hosted_mode_is_inert_and_existing_modes_unchanged(self):
        env = {"PUBLISH_MODE": "hosted-scope-probe",
               "PUBLISH_REQUEST_JSON": '{"scope_probe":"repository_creation_only","source_run_id":123,"source_comment_id":456}',
               "PUBLISH_LANE": "repo-create-browser-vm",
               "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR_ID": "41898282",
               "GITHUB_ACTOR": "github-actions[bot]", "GITHUB_TRIGGERING_ACTOR": "github-actions[bot]"}
        self.assertIsInstance(host.SCOPE_PROOF_AUTHORIZATION, gate.Authorization)
        self.assertEqual(host.request_from_env(env, object()), (None, None))
        for marker in (False, 0, "", "unqualified"):
            with mock.patch.object(host, "SCOPE_PROOF_AUTHORIZATION", marker):
                with self.assertRaisesRegex(host.HostError, "not authorized"):
                    host.request_from_env(env, object())
        authorization = gate.Authorization("CAK-424/synthetic-owner-approval", "a" * 64,
                                           datetime.now(timezone.utc).isoformat(), expiry())
        with mock.patch.object(host, "SCOPE_PROOF_AUTHORIZATION", authorization):
            self.assertEqual(host.request_from_env(env, object()), (None, None))
            for change in ({"PUBLISH_LANE": "other"},
                           {"PUBLISH_REQUEST_JSON": '{"scope_probe":"other"}'},
                           {"GITHUB_ACTOR_ID": "9"},
                           {"GITHUB_EVENT_NAME": "push"}):
                with self.assertRaises(host.HostError):
                    host.request_from_env(dict(env, **change), object())

    def test_same_broker_path_and_no_signer_read(self):
        sha = "a" * 40
        env = {"PATH": "/usr/bin", "OP_SERVICE_ACCOUNT_TOKEN": "synthetic-broker",
               "PUBLISH_APP_KEY_REF": "op://synthetic/app-key",
               "PUBLISH_MODE": "hosted-scope-probe",
               "PUBLISH_REQUEST_JSON": '{"scope_probe":"repository_creation_only","source_run_id":123,"source_comment_id":456}',
               "PUBLISH_LANE": "repo-create-browser-vm",
               "PUBLISH_HOST_SHA": sha, "PUBLISH_ENGINE_SHA": sha,
               "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": host.HOST_REPOSITORY,
               "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": sha,
               "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "123",
               "PUBLISH_SOURCE_RUN_ID": "123",
               "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_ACTOR_ID": "41898282",
               "GITHUB_ACTOR": "github-actions[bot]", "GITHUB_TRIGGERING_ACTOR": "github-actions[bot]"}
        with mock.patch.object(gate, "verify", side_effect=gate.GateError("synthetic gate stop")), \
             mock.patch.object(host, "_broker_read") as read:
            with self.assertRaisesRegex(host.HostError, "synthetic gate stop"):
                host.run(env, object(), None, None, scope_probe=True)
            read.assert_not_called()
        with mock.patch.object(gate, "verify", return_value={"source_run_id": 123}), \
             mock.patch.object(gate, "authorization_current", return_value=False), \
             mock.patch.object(host, "_broker_read") as read:
            with self.assertRaisesRegex(host.HostError, "authorization absent or expired"):
                host.run(env, object(), None, None, scope_probe=True)
            read.assert_not_called()
        with mock.patch.object(host, "_broker_read", return_value=b"synthetic-app-key") as read, \
             mock.patch.object(host, "_app_fingerprint", return_value=host.APP_KEY_FINGERPRINT), \
             mock.patch.object(host, "_app_jwt", return_value="synthetic-jwt"), \
             mock.patch.object(host, "SCOPE_PROOF_AUTHORIZATION",
                               gate.Authorization("CAK-424/synthetic-owner-approval", "a" * 64,
                                                  datetime.now(timezone.utc).isoformat(),
                                                  expiry())), \
             mock.patch.object(gate, "verify", return_value={"source_run_id": 123}), \
             mock.patch.object(proof, "prove", return_value={"result": "narrow_token_minted_and_revoked"}):
            self.assertEqual(host.run(env, object(), None, None, scope_probe=True)["result"],
                             "narrow_token_minted_and_revoked")
            self.assertEqual(read.call_count, 1)
            self.assertEqual(read.call_args.args[0], env["PUBLISH_APP_KEY_REF"])
        with mock.patch.object(host, "SCOPE_PROOF_AUTHORIZATION",
                               gate.Authorization("CAK-424/synthetic-owner-approval", "a" * 64,
                                                  datetime.now(timezone.utc).isoformat(),
                                                  expiry())), \
             mock.patch.object(gate, "verify", side_effect=gate.GateError("synthetic gate stop")), \
             mock.patch.object(host, "_broker_read") as read:
            with self.assertRaisesRegex(host.HostError, "synthetic gate stop"):
                host.run(env, object(), None, None, scope_probe=True)
            read.assert_not_called()
        with mock.patch.object(host, "SCOPE_PROOF_AUTHORIZATION",
                               gate.Authorization("CAK-424/synthetic-owner-approval", "a" * 64,
                                                  datetime.now(timezone.utc).isoformat(),
                                                  expiry())), \
             mock.patch.object(gate, "__file__", "/tmp/unreviewed.py"), \
             mock.patch.object(host, "_broker_read") as read:
            with self.assertRaisesRegex(host.HostError, "module mismatch"):
                host.run(env, object(), None, None, scope_probe=True)
            read.assert_not_called()
