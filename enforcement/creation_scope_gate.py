"""Pre-key, one-attempt gate for the hosted CAK-424 permission probe.

The authorization constant is deliberately unbound in the shipped host. A
separate reviewed activation must supply a short-lived exact approval record.
GitHub run history is the attempt ledger only inside that approval window.
"""

import base64
import binascii
from dataclasses import dataclass
import datetime as dt
import hashlib
import json
import re
import time
import urllib.error
import urllib.request


REPOSITORY = "ctrl-alt-keith/secrets-lifecycle"
SOURCE_WORKFLOW = "cak424-dispatch-proof.yml"
PUBLISHER_WORKFLOW = "pr-publisher.yml"
SOURCE_JOB = "scope_dispatch"
SOURCE_STEP = "Dispatch scope proof request"
SCOPE_RUN_NAME = "CAK-424 repository scope proof "
SOURCE_RUN_NAME = "CAK-424 scope source "
BOT_ID = 41898282
OWNER_ID = 1915588
API = "https://api.github.com"
SHA = re.compile(r"[0-9a-f]{40}\Z")
NUMBER = re.compile(r"[1-9][0-9]{0,19}\Z")


class GateError(RuntimeError):
    """Sanitized gate failure before the App key is read."""


@dataclass(frozen=True)
class Authorization:
    decision_id: str
    source_workflow_sha256: str
    not_before: str
    expires_at: str


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        if fp is not None:
            fp.close()
        raise GateError("GitHub gate redirect rejected")


def github_get(path, token):
    if (not isinstance(token, str) or not token or
            not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,4096}={0,2}", token)):
        raise GateError("Actions read token unavailable")
    if not (re.fullmatch(r"/repos/ctrl-alt-keith/secrets-lifecycle/actions/runs/[1-9][0-9]*(/jobs\?per_page=100)?", path)
            or re.fullmatch(r"/repos/ctrl-alt-keith/secrets-lifecycle/actions/workflows/pr-publisher\.yml/runs\?per_page=100", path)
            or re.fullmatch(r"/repos/ctrl-alt-keith/secrets-lifecycle/contents/\.github/workflows/cak424-dispatch-proof\.yml\?ref=[0-9a-f]{40}", path)):
        raise GateError("Actions read outside gate allowlist")
    request = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2026-03-10",
    })
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
            raw = response.read(1048577)
            if response.status != 200 or len(raw) > 1048576:
                raise GateError("Actions read status or size differs")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except GateError:
        raise
    except (OSError, urllib.error.URLError, ValueError, UnicodeError):
        raise GateError("Actions read unavailable or invalid") from None


def _identity(actor, expected_id, expected_login):
    return (isinstance(actor, dict) and actor.get("id") == expected_id
            and actor.get("login") == expected_login)


def _authorization_valid(authorization, now):
    if (not isinstance(authorization, Authorization)
            or not isinstance(authorization.decision_id, str)
            or not re.fullmatch(r"CAK-424/[A-Za-z0-9._-]{8,100}", authorization.decision_id)
            or not isinstance(authorization.source_workflow_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", authorization.source_workflow_sha256)):
        return False
    try:
        start = dt.datetime.fromisoformat(authorization.not_before.replace("Z", "+00:00"))
        expiry = dt.datetime.fromisoformat(authorization.expires_at.replace("Z", "+00:00"))
        lifetime = expiry - start
        elapsed = now - start
    except (AttributeError, TypeError, ValueError):
        return False
    return (dt.timedelta(0) <= elapsed < lifetime <= dt.timedelta(hours=24))


def authorization_current(authorization):
    return _authorization_valid(authorization, dt.datetime.now(dt.timezone.utc))


def _time(value):
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError
        return parsed
    except (AttributeError, TypeError, ValueError):
        raise GateError("workflow run time invalid") from None


def verify(env, authorization, *, get=github_get, now=None, wait=time.sleep,
           clock=None):
    """Require one successful source and exactly one publisher attempt."""
    clock = clock or (lambda: dt.datetime.now(dt.timezone.utc))
    now = clock() if now is None else now
    if not _authorization_valid(authorization, now):
        raise GateError("scope proof authorization absent or expired")
    host_sha = env.get("GITHUB_SHA", "")
    run_id = env.get("GITHUB_RUN_ID", "")
    if (not SHA.fullmatch(host_sha) or not NUMBER.fullmatch(run_id)
            or env.get("GITHUB_RUN_ATTEMPT") != "1"
            or env.get("GITHUB_ACTOR") != "github-actions[bot]"
            or env.get("GITHUB_ACTOR_ID") != str(BOT_ID)
            or env.get("GITHUB_TRIGGERING_ACTOR") != "github-actions[bot]"):
        raise GateError("publisher workflow identity differs")
    try:
        request = json.loads(env.get("PUBLISH_REQUEST_JSON", ""))
    except (TypeError, ValueError):
        raise GateError("scope proof request invalid") from None
    if (not isinstance(request, dict)
            or set(request) != {"scope_probe", "source_run_id", "source_comment_id"}
            or request["scope_probe"] != "repository_creation_only"
            or type(request["source_run_id"]) is not int
            or type(request["source_comment_id"]) is not int
            or not NUMBER.fullmatch(str(request["source_run_id"]))
            or not NUMBER.fullmatch(str(request["source_comment_id"]))):
        raise GateError("scope proof request invalid")
    source_id = request["source_run_id"]
    comment_id = request["source_comment_id"]
    if env.get("PUBLISH_SOURCE_RUN_ID") != str(source_id):
        raise GateError("publisher source run binding differs")
    prefix = f"/repos/{REPOSITORY}"
    token = env.get("GITHUB_TOKEN", "")
    for attempt in range(6):
        source = get(f"{prefix}/actions/runs/{source_id}", token)
        if source.get("status") == "completed":
            break
        if source.get("status") not in ("queued", "in_progress", "requested",
                                        "waiting", "pending") or attempt == 5:
            raise GateError("source workflow completion unavailable")
        wait(2)
    source_created = _time(source.get("created_at"))
    if (source_created < _time(authorization.not_before)
            or not dt.timedelta(0) <= now - source_created <= dt.timedelta(minutes=15)):
        raise GateError("source workflow outside approval window")
    if (source.get("id") != source_id
            or source.get("event") != "issue_comment"
            or source.get("path", "").split("@", 1)[0] !=
                f".github/workflows/{SOURCE_WORKFLOW}"
            or source.get("head_sha") != host_sha
            or source.get("head_branch") != "main"
            or source.get("run_attempt") != 1
            or source.get("status") != "completed"
            or source.get("conclusion") != "success"
            or source.get("display_title") != SOURCE_RUN_NAME + str(comment_id)
            or not _identity(source.get("actor"), OWNER_ID, "keith-minnig")
            or not _identity(source.get("triggering_actor"), OWNER_ID, "keith-minnig")
            or not isinstance(source.get("repository"), dict)
            or source["repository"].get("full_name") != REPOSITORY):
        raise GateError("source workflow run identity differs")
    jobs = get(f"{prefix}/actions/runs/{source_id}/jobs?per_page=100", token)
    listed = jobs.get("jobs")
    if (jobs.get("total_count") not in (1, 2) or not isinstance(listed, list)
            or len(listed) != jobs["total_count"]):
        raise GateError("source job inventory differs")
    successful = [job for job in listed if job.get("conclusion") == "success"]
    if (len(successful) != 1 or successful[0].get("name") != SOURCE_JOB
            or any(job.get("name") != "dispatch_receipt" or
                       job.get("conclusion") != "skipped" for job in listed
                       if job is not successful[0])
            or successful[0].get("run_id") != source_id
            or successful[0].get("head_sha") != host_sha
            or not isinstance(successful[0].get("steps"), list)
            or not any(step.get("name") == SOURCE_STEP
                       and step.get("conclusion") == "success"
                       for step in successful[0]["steps"])):
        raise GateError("source dispatch job differs")
    contents = get(f"{prefix}/contents/.github/workflows/{SOURCE_WORKFLOW}?ref={host_sha}", token)
    if contents.get("encoding") != "base64" or not isinstance(contents.get("content"), str):
        raise GateError("source workflow content unavailable")
    try:
        source_bytes = base64.b64decode(contents["content"].replace("\n", ""), validate=True)
    except (ValueError, binascii.Error):
        raise GateError("source workflow content invalid") from None
    if hashlib.sha256(source_bytes).hexdigest() != authorization.source_workflow_sha256:
        raise GateError("source workflow revision differs from approval")
    current = get(f"{prefix}/actions/runs/{run_id}", token)
    current_created = _time(current.get("created_at"))
    if (current.get("id") != int(run_id)
            or current.get("event") != "workflow_dispatch"
            or current.get("status") != "in_progress"
            or current.get("path", "").split("@", 1)[0] !=
                f".github/workflows/{PUBLISHER_WORKFLOW}"
            or current.get("head_sha") != host_sha
            or current.get("head_branch") != "main"
            or current.get("run_attempt") != 1
            or current.get("display_title") != SCOPE_RUN_NAME + str(source_id)
            or not _identity(current.get("actor"), BOT_ID, "github-actions[bot]")
            or not _identity(current.get("triggering_actor"), BOT_ID, "github-actions[bot]")
            or current_created < source_created
            or not dt.timedelta(0) <= now - current_created <= dt.timedelta(minutes=15)):
        raise GateError("publisher run identity or source binding differs")
    runs = get(f"{prefix}/actions/workflows/{PUBLISHER_WORKFLOW}/runs?per_page=100", token)
    listed = runs.get("workflow_runs")
    count = runs.get("total_count")
    if (type(count) is not int or not 1 <= count <= 100
            or not isinstance(listed, list) or len(listed) != count):
        raise GateError("publisher attempt history incomplete")
    attempts = [item for item in listed if isinstance(item.get("display_title"), str)
                and item["display_title"].startswith(SCOPE_RUN_NAME)]
    if (len(attempts) != 1 or attempts[0].get("id") != int(run_id)
            or attempts[0].get("event") != "workflow_dispatch"
            or attempts[0].get("head_sha") != host_sha
            or attempts[0].get("run_attempt") != 1
            or attempts[0].get("display_title") != current["display_title"]):
        raise GateError("scope proof already attempted or history differs")
    if not _authorization_valid(authorization, clock()):
        raise GateError("scope proof authorization absent or expired")
    return {"source_run_id": source_id, "source_comment_id": comment_id,
            "publisher_run_id": int(run_id), "approval": authorization.decision_id}
