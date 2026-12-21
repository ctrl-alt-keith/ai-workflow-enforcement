"""Offline transport-only proof for exact-admitted private targets; no host qualification."""

from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import unittest
from unittest import mock
import urllib.error

from enforcement import private_repository_create as creator
from enforcement import creation_scope_probe as proof


TARGET = "ctrl-alt-keith/synthetic-private-example"


def create(*, transport, target=TARGET, authorized=TARGET, allow_create=lambda: True):
    return creator.create("synthetic-jwt", requested_target=target,
                          authorized_target=authorized, authorize=allow_create,
                          allow_create=allow_create, transport=transport)


def repo(ident=42, private=True):
    return {"id": ident, "name": TARGET.split("/", 1)[1], "full_name": TARGET,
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
        if method == "GET" and path == f"/repos/{TARGET}":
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
    def test_target_and_authority_rejected_before_any_transport(self):
        for target, authorized, allow in (
            (TARGET, "ctrl-alt-keith/different", lambda: True),
            ("other-owner/example", "other-owner/example", lambda: True),
            ("ctrl-alt-keith/a/../b", "ctrl-alt-keith/a/../b", lambda: True),
            (TARGET, TARGET, None),
            (TARGET, TARGET, lambda: 1),
            (TARGET, TARGET, lambda: False),
        ):
            with self.subTest(target=target):
                fake = Transport()
                with self.assertRaises(creator.CreateError):
                    create(transport=fake, target=target, authorized=authorized, allow_create=allow)
                self.assertEqual(fake.calls, [])

    def test_recheck_after_absence_and_before_post(self):
        calls = iter((True, False))
        fake = Transport()
        with self.assertRaisesRegex(creator.CreateError, "authorization"):
            create(transport=fake, allow_create=lambda: next(calls))
        self.assertEqual([c[0] for c in fake.calls], ["GET", "GET", "POST", "GET", "DELETE"])
        self.assertFalse(any(c[1] == "/orgs/ctrl-alt-keith/repos" for c in fake.calls))

    def test_request_allowlist_keeps_private_and_empty(self):
        for payload in (dict(creator.body(TARGET), private=False),
                        dict(creator.body(TARGET), visibility="public"),
                        dict(creator.body(TARGET), auto_init=True),
                        dict(creator.body(TARGET), name="different")):
            with self.assertRaises(creator.CreateError):
                creator._allowed(TARGET, "POST", "/orgs/ctrl-alt-keith/repos", payload)
        with self.assertRaises(creator.CreateError):
            creator._allowed(TARGET, "GET", "/repos/ctrl-alt-keith/different", None)

    def test_fixed_private_create_readback_and_revoke(self):
        fake = Transport()
        receipt = create(transport=fake)
        self.assertEqual(receipt["repository_id"], 42)
        self.assertEqual(receipt["private"], True)
        self.assertEqual([c[0] for c in fake.calls],
                         ["GET", "GET", "POST", "GET", "POST", "GET", "DELETE"])
        self.assertEqual(fake.calls[4], ("POST", "/orgs/ctrl-alt-keith/repos", creator.body(TARGET)))
        self.assertNotIn("synthetic-token", str(receipt))

    def test_preflight_and_scope_fail_before_create(self):
        for fake in (Transport(existing=True), Transport(selection="selected"),
                     Transport(grant={"token": "synthetic-token",
                                      "permissions": {"administration": "write"},
                                      "expires_at": (datetime.now(timezone.utc) +
                                                     timedelta(minutes=20)).isoformat()})):
            with self.subTest(fake=fake):
                with self.assertRaises(creator.CreateError):
                    create(transport=fake)
                self.assertFalse(any(c[1] == "/orgs/ctrl-alt-keith/repos" for c in fake.calls))
        fake = Transport()
        with self.assertRaisesRegex(creator.CreateError, "authorization"):
            create(transport=fake, allow_create=lambda: False)
        self.assertEqual([c[0] for c in fake.calls],
                         [])

    def test_uncertain_create_or_readback_never_retries_and_revokes(self):
        for fake in (Transport(create_error=RuntimeError("synthetic-secret")),
                     Transport(created=repo(private=False)),
                     Transport(readback=repo(ident=43))):
            with self.subTest(fake=fake):
                with self.assertRaisesRegex(creator.CreateError, "uncertain") as caught:
                    create(transport=fake)
                self.assertNotIn("synthetic-secret", str(caught.exception))
                self.assertEqual(sum(c[1] == "/orgs/ctrl-alt-keith/repos" for c in fake.calls), 1)
                self.assertEqual(fake.calls[-1][0], "DELETE")
        fake = Transport(revoke_error=True)
        with self.assertRaisesRegex(creator.CreateError, "revocation uncertain"):
            create(transport=fake)

    def test_api_allowlist_rejects_other_mutations(self):
        for method, path, body in (("POST", "/orgs/ctrl-alt-keith/repos",
                                   {"name": "other", "private": True}),
                                  ("POST", "/orgs/ctrl-alt-keith/repos",
                                   {"name": TARGET.split("/", 1)[1]}),
                                  ("DELETE", f"/repos/{TARGET}", None)):
            with self.assertRaisesRegex(creator.CreateError, "outside exact"):
                creator._allowed(TARGET, method, path, body)

    def test_mint_http_error_returns_token_for_revocation(self):
        class Opener:
            def open(self, request, timeout):
                body = json.dumps({"token": "synthetic-token"}).encode()
                raise urllib.error.HTTPError("synthetic", 422, "", {}, BytesIO(body))
        with mock.patch.object(creator.urllib.request, "build_opener", return_value=Opener()):
            with self.assertRaises(proof.MintUncertain) as caught:
                creator.api(TARGET, "POST", "/app/installations/9/access_tokens",
                            "synthetic-jwt", {"permissions": proof.REQUESTED})
        self.assertEqual(caught.exception.token, "synthetic-token")
        fake = Transport()
        def transport(method, path, bearer, payload=None):
            if method == "POST" and path.endswith("/access_tokens"):
                fake.calls.append((method, path, payload))
                raise proof.MintUncertain("synthetic-token")
            return fake(method, path, bearer, payload)
        with self.assertRaisesRegex(creator.CreateError, "issuance uncertain"):
            create(transport=transport)
        self.assertEqual(fake.calls[-1][0], "DELETE")


if __name__ == "__main__":
    unittest.main()
