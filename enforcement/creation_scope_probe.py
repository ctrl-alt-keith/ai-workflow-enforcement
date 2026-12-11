"""One repository-creation permission mint/revoke proof; no repository API."""

import datetime as dt
import json
import re
import urllib.error
import urllib.request


ORG = "ctrl-alt-keith"
APP_ID = 5321503
APP_SLUG = "ctrl-alt-keith-automation"
APP_CLIENT_ID = "Iv23li3PNJgEEd6o4WcN"
REQUESTED = {"repository_creation": "write"}
API = "https://api.github.com"


class ProbeError(RuntimeError):
    """Fixed diagnostic with no provider body or credential material."""


class MintUncertain(ProbeError):
    def __init__(self, token=None):
        super().__init__("installation token issuance uncertain; do not retry")
        self.token = token


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        if fp is not None:
            fp.close()
        raise ProbeError("GitHub redirect rejected")


def header_safe_token(token):
    return (isinstance(token, str)
            and re.fullmatch(r"[A-Za-z0-9._~+/-]{1,4096}={0,2}", token) is not None)


def _allowed(method, path, payload):
    if method == "GET" and path in ("/app", f"/orgs/{ORG}/installation") and payload is None:
        return 200
    if (method == "POST"
            and re.fullmatch(r"/app/installations/[1-9][0-9]*/access_tokens", path)
            and payload == {"permissions": REQUESTED}):
        return 201
    if method == "DELETE" and path == "/installation/token" and payload is None:
        return 204
    raise ProbeError("API request outside scope proof allowlist")


def api(method, path, bearer, payload=None):
    expected = _allowed(method, path, payload)
    body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode()
    request = urllib.request.Request(API + path, data=body, method=method, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + bearer,
        "X-GitHub-Api-Version": "2026-03-10",
        **({"Content-Type": "application/json"} if body is not None else {}),
    })
    try:
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=30) as response:
                status, raw = response.status, response.read(262145)
        except urllib.error.HTTPError as error:
            try:
                if method != "POST":
                    raise ProbeError("GitHub scope proof HTTP error") from None
                status, raw = error.code, error.read(262145)
            finally:
                error.close()
        if len(raw) > 262144:
            if method == "POST":
                raise MintUncertain()
            raise ProbeError("GitHub scope proof response oversized")
        if expected == 204:
            if status != 204 or raw:
                raise ProbeError("token revocation response differs")
            return {}
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError):
            if method == "POST":
                raise MintUncertain() from None
            raise ProbeError("GitHub scope proof response invalid") from None
        if not isinstance(result, dict):
            if method == "POST":
                raise MintUncertain()
            raise ProbeError("GitHub scope proof response invalid")
        if method == "POST" and status != expected:
            raise MintUncertain(result.get("token"))
        if method != "POST" and status != expected:
            raise ProbeError("GitHub scope proof status differs")
        return result
    except MintUncertain:
        raise
    except ProbeError:
        if method == "POST":
            raise MintUncertain() from None
        raise
    except Exception:
        if method == "POST":
            raise MintUncertain() from None
        raise ProbeError("GitHub scope proof transport failed") from None


def exact_permissions(value):
    return (isinstance(value, dict)
            and value.get("repository_creation") == "write"
            and set(value) in ({"repository_creation"}, {"repository_creation", "metadata"})
            and value.get("metadata", "read") == "read")


def valid_expiry(value):
    try:
        expiry = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        remaining = expiry - dt.datetime.now(dt.timezone.utc)
    except (AttributeError, TypeError, ValueError):
        return False
    return dt.timedelta(0) < remaining <= dt.timedelta(hours=1, minutes=1)


def prove(jwt, transport=api, allow_mint=None):
    """Read App identity, mint once with exact scope, and revoke on return."""
    app = transport("GET", "/app", jwt)
    if (not isinstance(app, dict) or app.get("id") != APP_ID
            or app.get("slug") != APP_SLUG or app.get("client_id") != APP_CLIENT_ID):
        raise ProbeError("GitHub App identity differs")
    installation = transport("GET", f"/orgs/{ORG}/installation", jwt)
    account = installation.get("account") if isinstance(installation, dict) else None
    if (not isinstance(installation, dict)
            or installation.get("app_id") != APP_ID
            or installation.get("app_slug") != APP_SLUG
            or installation.get("suspended_at") is not None
            or installation.get("target_type") != "Organization"
            or not isinstance(account, dict) or account.get("login") != ORG
            or account.get("type") != "Organization"
            or type(installation.get("id")) is not int or installation["id"] <= 0
            or not isinstance(installation.get("permissions"), dict)
            or installation["permissions"].get("repository_creation") != "write"):
        raise ProbeError("organization installation identity or grant differs")
    if allow_mint is not None and not allow_mint():
        raise ProbeError("scope proof authorization absent or expired")
    try:
        grant = transport("POST", f"/app/installations/{installation['id']}/access_tokens",
                          jwt, {"permissions": REQUESTED})
        uncertain = False
        token = grant.get("token") if isinstance(grant, dict) else None
    except MintUncertain as error:
        grant, uncertain, token = {}, True, error.token
    except Exception:
        raise ProbeError("installation token issuance uncertain; no returned token; do not retry") from None
    if not header_safe_token(token):
        raise ProbeError("installation token issuance uncertain; returned token cannot be safely revoked; do not retry")
    try:
        if uncertain:
            raise ProbeError("installation token issuance uncertain; returned token revoked; do not retry")
        if not exact_permissions(grant.get("permissions")) or not valid_expiry(grant.get("expires_at")):
            raise ProbeError("installation token permission or expiry differs")
    finally:
        try:
            transport("DELETE", "/installation/token", token)
        except Exception:
            raise ProbeError("token revocation uncertain; minted token may remain valid up to one hour") from None
    return {"result": "narrow_token_minted_and_revoked", "app_id": APP_ID,
            "installation_id": installation["id"],
            "permissions": ["repository_creation:write", *(
                ["metadata:read"] if "metadata" in grant["permissions"] else [])]}
