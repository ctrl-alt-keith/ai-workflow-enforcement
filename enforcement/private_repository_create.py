"""Private repository creation with a narrow, revocable App token.

An exact host-admitted target is required; this module does not grant authority. A create request is
never repeated after an uncertain response; the caller must reconcile by ID.
"""

import json
import re
import urllib.error
import urllib.request

from enforcement.creation_scope_probe import (APP_CLIENT_ID, APP_ID, APP_SLUG,
                                               MintUncertain, ORG, REQUESTED,
                                               exact_permissions,
                                               header_safe_token, valid_expiry)


def checked_target(requested_target, authorized_target):
    if (not isinstance(requested_target, str)
            or not re.fullmatch(r"ctrl-alt-keith/[a-z0-9][a-z0-9-]{0,99}", requested_target)
            or requested_target != authorized_target):
        raise CreateError("explicit target authorization differs")
    return requested_target


def body(target):
    return {"name": target.split("/", 1)[1], "private": True,
            "visibility": "private", "auto_init": False}


API = "https://api.github.com"


class CreateError(RuntimeError):
    """A fixed diagnostic with no provider body or credential material."""


class CreateUncertain(CreateError):
    def __init__(self, token=None):
        super().__init__("repository creation outcome uncertain; do not retry")
        self.token = token


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        if fp is not None:
            fp.close()
        raise CreateError("GitHub redirect rejected")


def _allowed(target, method, path, payload):
    if method == "GET" and payload is None and path in (
            "/app", f"/orgs/{ORG}/installation", f"/repos/{target}"):
        return
    if (method == "POST" and re.fullmatch(
            r"/app/installations/[1-9][0-9]*/access_tokens", path)
            and payload == {"permissions": REQUESTED}):
        return
    if method == "POST" and path == f"/orgs/{ORG}/repos" and payload == body(target):
        return
    if method == "DELETE" and path == "/installation/token" and payload is None:
        return
    raise CreateError("GitHub request outside exact private-target allowlist")


def api(target, method, path, bearer, payload=None):
    _allowed(target, method, path, payload)
    if not header_safe_token(bearer):
        raise CreateError("GitHub bearer unavailable")
    body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    request = urllib.request.Request(API + path, data=body, method=method,
                                     headers={"Accept": "application/vnd.github+json",
                                              "Authorization": "Bearer " + bearer,
                                              "X-GitHub-Api-Version": "2026-03-10",
                                              **({"Content-Type": "application/json"}
                                                 if body is not None else {})})
    try:
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
                status, raw = response.status, response.read(262145)
        except urllib.error.HTTPError as error:
            try:
                status, raw = error.code, error.read(262145)
            finally:
                error.close()
        if len(raw) > 262144:
            if method == "POST" and path.endswith("/access_tokens"):
                raise MintUncertain()
            raise CreateError("GitHub response oversized")
        if method == "DELETE":
            if status != 204 or raw:
                raise CreateError("token revocation response differs")
            return status, {}
        if method == "GET" and path == f"/repos/{target}" and status == 404:
            return status, {}
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError):
            if method == "POST" and path.endswith("/access_tokens"):
                raise MintUncertain() from None
            raise CreateError("GitHub response invalid") from None
        expected = 201 if method == "POST" else 200
        if status != expected or not isinstance(result, dict):
            if method == "POST" and path.endswith("/access_tokens"):
                raise MintUncertain(result.get("token") if isinstance(result, dict) else None)
            raise CreateError("GitHub status or response differs")
        return status, result
    except (CreateError, MintUncertain):
        raise
    except Exception:
        if method == "POST" and path.endswith("/access_tokens"):
            raise MintUncertain() from None
        raise CreateError("GitHub transport failed") from None


def _repository(value, target):
    owner = value.get("owner") if isinstance(value, dict) else None
    return (isinstance(value, dict) and type(value.get("id")) is int
            and value["id"] > 0 and value.get("name") == target.split("/", 1)[1]
            and value.get("full_name") == target
            and value.get("private") is True
            and value.get("visibility") == "private"
            and isinstance(owner, dict) and owner.get("login") == ORG
            and owner.get("type") == "Organization")


def create(jwt, *, requested_target, authorized_target, authorize, allow_create, transport=None):
    """One mint, one private POST, independent GET, and token revocation."""
    target = checked_target(requested_target, authorized_target)
    if (not callable(authorize) or not callable(allow_create)
            or authorize() is not True):
        raise CreateError("repository creation authorization absent")
    if transport is None:
        transport = lambda method, path, bearer, payload=None: api(
            target, method, path, bearer, payload)
    _, app = transport("GET", "/app", jwt)
    if (app.get("id") != APP_ID or app.get("slug") != APP_SLUG
            or app.get("client_id") != APP_CLIENT_ID):
        raise CreateError("GitHub App identity differs")
    _, installation = transport("GET", f"/orgs/{ORG}/installation", jwt)
    account = installation.get("account")
    if (installation.get("app_id") != APP_ID
            or installation.get("app_slug") != APP_SLUG
            or installation.get("suspended_at") is not None
            or installation.get("target_type") != "Organization"
            or installation.get("repository_selection") != "all"
            or type(installation.get("id")) is not int or installation["id"] <= 0
            or not isinstance(account, dict) or account.get("login") != ORG
            or account.get("type") != "Organization"
            or not isinstance(installation.get("permissions"), dict)
            or installation["permissions"].get("repository_creation") != "write"):
        raise CreateError("organization installation identity, selection or grant differs")
    token = None
    create_started = False
    created_id = None
    try:
        try:
            _, grant = transport("POST", f"/app/installations/{installation['id']}/access_tokens",
                                 jwt, {"permissions": REQUESTED})
            token = grant.get("token") if isinstance(grant, dict) else None
        except MintUncertain as error:
            token = error.token
            raise CreateError("installation token issuance uncertain; do not retry") from None
        except Exception:
            raise CreateError("installation token issuance uncertain; do not retry") from None
        if not header_safe_token(token):
            raise CreateError("installation token unavailable for safe revocation")
        if not exact_permissions(grant.get("permissions")) or not valid_expiry(grant.get("expires_at")):
            raise CreateError("installation token scope or expiry differs")
        status, existing = transport("GET", f"/repos/{target}", token)
        if status != 404 or existing:
            raise CreateError("target already exists or preflight ambiguous")
        if allow_create() is not True:
            raise CreateError("repository creation authorization absent")
        create_started = True
        status, created = transport("POST", f"/orgs/{ORG}/repos", token, body(target))
        if status != 201 or not _repository(created, target):
            raise CreateUncertain()
        status, readback = transport("GET", f"/repos/{target}", token)
        if status != 200 or not _repository(readback, target) or readback["id"] != created["id"]:
            raise CreateUncertain()
        created_id = readback["id"]
        return {"result": "private_repository_created", "repository": target,
                "repository_id": created_id, "private": True,
                "app_id": APP_ID, "installation_id": installation["id"]}
    except CreateUncertain:
        raise
    except Exception:
        if create_started:
            raise CreateUncertain() from None
        raise
    finally:
        if header_safe_token(token):
            try:
                transport("DELETE", "/installation/token", token)
            except Exception:
                detail = f"; repository_id={created_id}" if created_id is not None else ""
                raise CreateError("token revocation uncertain" + detail +
                                  "; reconcile target; do not retry") from None
