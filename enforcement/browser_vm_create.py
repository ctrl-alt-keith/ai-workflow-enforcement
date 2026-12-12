"""Fixed private browser-vm creation with a narrow, revocable App token.

Only the exact organization/name and visibility are accepted. A create request is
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


TARGET = "ctrl-alt-keith/browser-vm"
BODY = {"name": "browser-vm", "private": True, "visibility": "private",
        "auto_init": False}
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


def _allowed(method, path, payload):
    if method == "GET" and payload is None and path in (
            "/app", f"/orgs/{ORG}/installation", f"/repos/{TARGET}"):
        return
    if (method == "POST" and re.fullmatch(
            r"/app/installations/[1-9][0-9]*/access_tokens", path)
            and payload == {"permissions": REQUESTED}):
        return
    if method == "POST" and path == f"/orgs/{ORG}/repos" and payload == BODY:
        return
    if method == "DELETE" and path == "/installation/token" and payload is None:
        return
    raise CreateError("GitHub request outside fixed browser-vm allowlist")


def api(method, path, bearer, payload=None):
    _allowed(method, path, payload)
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
        if method == "GET" and path == f"/repos/{TARGET}" and status == 404:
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


def _repository(value):
    owner = value.get("owner") if isinstance(value, dict) else None
    return (isinstance(value, dict) and type(value.get("id")) is int
            and value["id"] > 0 and value.get("name") == "browser-vm"
            and value.get("full_name") == TARGET
            and value.get("private") is True
            and value.get("visibility") == "private"
            and isinstance(owner, dict) and owner.get("login") == ORG
            and owner.get("type") == "Organization")


def create(jwt, *, transport=api, allow_create=None):
    """One mint, one private POST, independent GET, and token revocation."""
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
        status, existing = transport("GET", f"/repos/{TARGET}", token)
        if status != 404 or existing:
            raise CreateError("target already exists or preflight ambiguous")
        if allow_create is not None and not allow_create():
            raise CreateError("repository creation authorization absent")
        create_started = True
        status, created = transport("POST", f"/orgs/{ORG}/repos", token, BODY)
        if status != 201 or not _repository(created):
            raise CreateUncertain()
        status, readback = transport("GET", f"/repos/{TARGET}", token)
        if status != 200 or not _repository(readback) or readback["id"] != created["id"]:
            raise CreateUncertain()
        created_id = readback["id"]
        return {"result": "private_repository_created", "repository": TARGET,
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
