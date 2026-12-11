"""Pre-key gate for one reviewed, fixed browser-vm creation request."""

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


HOST = "ctrl-alt-keith/secrets-lifecycle"
SOURCE_WORKFLOW = "cak424-create-bridge.yml"
PUBLISHER_WORKFLOW = "pr-publisher.yml"
COMMAND = "/cak424-create-browser-vm-v1"
SOURCE_RUN_NAME = "CAK-424 create source "
CREATE_RUN_NAME = "CAK-424 private browser-vm create "
OWNER_ID = 1915588
BOT_ID = 41898282
API = "https://api.github.com"
NUMBER = re.compile(r"[1-9][0-9]{0,19}\Z")
SHA = re.compile(r"[0-9a-f]{40}\Z")


class GateError(RuntimeError):
    """Sanitized stop before App key access."""


@dataclass(frozen=True)
class Authorization:
    decision_id: str
    source_workflow_sha256: str
    publisher_workflow_sha256: str
    target: str = "ctrl-alt-keith/browser-vm"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, newurl):
        if fp is not None:
            fp.close()
        raise GateError("GitHub gate redirect rejected")


def github_get(path, token):
    prefix = f"/repos/{HOST}"
    paths = (rf"{prefix}/actions/runs/[1-9][0-9]*(/jobs\?per_page=100)?",
             rf"{prefix}/actions/workflows/pr-publisher\.yml/runs\?per_page=100",
             rf"{prefix}/contents/\.github/workflows/cak424-create-bridge\.yml\?ref=[0-9a-f]{{40}}",
             rf"{prefix}/contents/\.github/workflows/pr-publisher\.yml\?ref=[0-9a-f]{{40}}",
             rf"{prefix}/issues/comments/[1-9][0-9]*",
             rf"{prefix}/issues/67/comments\?per_page=100")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/-]{1,4096}={0,2}", token):
        raise GateError("Actions read token unavailable")
    if not any(re.fullmatch(pattern, path) for pattern in paths):
        raise GateError("Actions read outside create gate allowlist")
    request = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json", "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2026-03-10"})
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=15) as response:
            raw = response.read(1048577)
            if response.status != 200 or len(raw) > 1048576:
                raise GateError("Actions read status or size differs")
        return json.loads(raw)
    except GateError:
        raise
    except (OSError, urllib.error.URLError, ValueError, UnicodeError):
        raise GateError("Actions read unavailable or invalid") from None


def _actor(value, ident, login):
    return isinstance(value, dict) and value.get("id") == ident and value.get("login") == login


def _time(value):
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.utcoffset() is None:
            raise ValueError
        return parsed
    except (AttributeError, TypeError, ValueError):
        raise GateError("workflow time invalid") from None


def _request(env):
    try:
        document = json.loads(env.get("PUBLISH_REQUEST_JSON", ""))
    except (ValueError, TypeError):
        raise GateError("create request invalid") from None
    if (not isinstance(document, dict)
            or set(document) != {"create", "source_run_id", "source_comment_id"}
            or document["create"] != "browser-vm"
            or type(document["source_run_id"]) is not int
            or type(document["source_comment_id"]) is not int
            or not NUMBER.fullmatch(str(document["source_run_id"]))
            or not NUMBER.fullmatch(str(document["source_comment_id"]))
            or env.get("PUBLISH_SOURCE_RUN_ID") != str(document["source_run_id"])):
        raise GateError("create request invalid")
    return document


def _workflow_bytes(contents):
    if not isinstance(contents, dict) or contents.get("encoding") != "base64":
        raise GateError("workflow content unavailable")
    try:
        return base64.b64decode(contents["content"].replace("\n", ""), validate=True)
    except (KeyError, AttributeError, ValueError, binascii.Error):
        raise GateError("workflow content invalid") from None


def _publisher_digest(contents, engine_sha):
    try:
        value = _workflow_bytes(contents).decode("utf-8")
        prefix, scope = value.split("\n  create_browser_vm:\n", 1)
    except (UnicodeError, ValueError):
        raise GateError("publisher workflow shape differs") from None
    pattern = r"(?m)^(          (?:ref|PUBLISH_ENGINE_SHA): )([0-9a-f]{40})$"
    pins = re.findall(pattern, scope)
    if len(pins) != 3 or any(sha != engine_sha for _, sha in pins):
        raise GateError("publisher engine pins differ")
    markers = ("      - name: Checkout reviewed Enforcement code\n",
               "      - name: Validate fixed create request before broker access\n",
               "      - name: Install 1Password CLI\n",
               "      - name: Create and verify private browser-vm repository\n")
    if any(scope.count(marker) != 1 for marker in markers) or re.search(r"(?m)^  [A-Za-z_][A-Za-z_0-9]*:$", scope):
        raise GateError("publisher step shape differs")
    checkout = scope.split(markers[0], 1)[1].split(markers[1], 1)[0]
    validate = scope.split(markers[1], 1)[1].split(markers[2], 1)[0]
    create = scope.split(markers[3], 1)[1]
    if (len(re.findall(pattern, checkout)) != 1 or
            re.findall(pattern, checkout)[0][0].strip() != "ref:" or
            len(re.findall(pattern, validate)) != 1 or
            re.findall(pattern, validate)[0][0].strip() != "PUBLISH_ENGINE_SHA:" or
            len(re.findall(pattern, create)) != 1 or
            re.findall(pattern, create)[0][0].strip() != "PUBLISH_ENGINE_SHA:"):
        raise GateError("publisher engine pin placement differs")
    normalized = re.sub(pattern, lambda match: match.group(1) + "<REVIEWED_ENGINE_SHA>", scope)
    return hashlib.sha256((prefix + "\n  create_browser_vm:\n" + normalized).encode()).hexdigest()


def verify(env, authorization, *, get=github_get, now=None, wait=time.sleep):
    """Bind one immutable source/comment and reject visible prior create runs."""
    if (not isinstance(authorization, Authorization)
            or not isinstance(authorization.decision_id, str)
            or not re.fullmatch(r"CAK-424/[A-Za-z0-9._-]{8,100}", authorization.decision_id)
            or authorization.target != "ctrl-alt-keith/browser-vm"
            or not isinstance(authorization.source_workflow_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", authorization.source_workflow_sha256)
            or not isinstance(authorization.publisher_workflow_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", authorization.publisher_workflow_sha256)):
        raise GateError("create authorization absent or invalid")
    now = dt.datetime.now(dt.timezone.utc) if now is None else now
    host_sha, run_id = env.get("GITHUB_SHA", ""), env.get("GITHUB_RUN_ID", "")
    if (not SHA.fullmatch(host_sha) or not NUMBER.fullmatch(run_id)
            or env.get("GITHUB_RUN_ATTEMPT") != "1"
            or env.get("GITHUB_ACTOR") != "github-actions[bot]"
            or env.get("GITHUB_ACTOR_ID") != str(BOT_ID)
            or env.get("GITHUB_TRIGGERING_ACTOR") != "github-actions[bot]"):
        raise GateError("publisher workflow identity differs")
    request = _request(env)
    source_id, comment_id = request["source_run_id"], request["source_comment_id"]
    prefix = f"/repos/{HOST}"
    token = env.get("GITHUB_TOKEN", "")
    for attempt in range(6):
        source = get(f"{prefix}/actions/runs/{source_id}", token)
        if source.get("status") == "completed":
            break
        if source.get("status") not in ("queued", "in_progress", "requested", "waiting", "pending") or attempt == 5:
            raise GateError("source completion unavailable")
        wait(2)
    created = _time(source.get("created_at"))
    if not dt.timedelta(0) <= now - created <= dt.timedelta(minutes=15):
        raise GateError("source run not fresh")
    if (source.get("id") != source_id or source.get("event") != "issue_comment"
            or source.get("path", "").split("@", 1)[0] != f".github/workflows/{SOURCE_WORKFLOW}"
            or source.get("head_sha") != host_sha or source.get("head_branch") != "main"
            or source.get("run_attempt") != 1 or source.get("conclusion") != "success"
            or source.get("display_title") != SOURCE_RUN_NAME + str(comment_id)
            or not _actor(source.get("actor"), OWNER_ID, "keith-minnig")
            or not _actor(source.get("triggering_actor"), OWNER_ID, "keith-minnig")
            or not isinstance(source.get("repository"), dict)
            or source["repository"].get("full_name") != HOST):
        raise GateError("source run identity differs")
    jobs = get(f"{prefix}/actions/runs/{source_id}/jobs?per_page=100", token)
    listed = jobs.get("jobs") if isinstance(jobs, dict) else None
    if (not isinstance(listed, list) or jobs.get("total_count") != 1 or len(listed) != 1
            or listed[0].get("run_id") != source_id
            or listed[0].get("head_sha") != host_sha
            or listed[0].get("name") != "create_dispatch"
            or listed[0].get("conclusion") != "success"
            or not isinstance(listed[0].get("steps"), list)
            or not any(step.get("name") == "Dispatch fixed browser-vm create"
                       and step.get("conclusion") == "success" for step in listed[0]["steps"])):
        raise GateError("source dispatch job differs")
    contents = get(f"{prefix}/contents/.github/workflows/{SOURCE_WORKFLOW}?ref={host_sha}", token)
    source_bytes = _workflow_bytes(contents)
    if hashlib.sha256(source_bytes).hexdigest() != authorization.source_workflow_sha256:
        raise GateError("source workflow revision differs")
    publisher = get(f"{prefix}/contents/.github/workflows/{PUBLISHER_WORKFLOW}?ref={host_sha}", token)
    if _publisher_digest(publisher, env.get("PUBLISH_ENGINE_SHA", "")) != authorization.publisher_workflow_sha256:
        raise GateError("publisher workflow revision differs")
    comment = get(f"{prefix}/issues/comments/{comment_id}", token)
    comments = get(f"{prefix}/issues/67/comments?per_page=100", token)
    if (not isinstance(comment, dict) or comment.get("id") != comment_id
            or comment.get("body") != COMMAND
            or comment.get("issue_url") != f"{API}{prefix}/issues/67"
            or comment.get("created_at") != comment.get("updated_at")
            or not _actor(comment.get("user"), OWNER_ID, "keith-minnig")
            or not isinstance(comments, list) or len(comments) >= 100
            or sum(item.get("id") == comment_id for item in comments if isinstance(item, dict)) != 1
            or sum(item.get("body") == COMMAND for item in comments if isinstance(item, dict)) != 1):
        raise GateError("create comment missing, edited or repeated")
    current = get(f"{prefix}/actions/runs/{run_id}", token)
    current_created = _time(current.get("created_at"))
    if (current.get("id") != int(run_id) or current.get("event") != "workflow_dispatch"
            or current.get("status") != "in_progress"
            or current.get("path", "").split("@", 1)[0] != f".github/workflows/{PUBLISHER_WORKFLOW}"
            or current.get("head_sha") != host_sha or current.get("head_branch") != "main"
            or current.get("run_attempt") != 1
            or current.get("display_title") != CREATE_RUN_NAME + str(source_id)
            or not _actor(current.get("actor"), BOT_ID, "github-actions[bot]")
            or not _actor(current.get("triggering_actor"), BOT_ID, "github-actions[bot]")
            or current_created < created
            or not dt.timedelta(0) <= now - current_created <= dt.timedelta(minutes=15)):
        raise GateError("create run identity differs")
    runs = get(f"{prefix}/actions/workflows/{PUBLISHER_WORKFLOW}/runs?per_page=100", token)
    listed = runs.get("workflow_runs") if isinstance(runs, dict) else None
    count = runs.get("total_count") if isinstance(runs, dict) else None
    if type(count) is not int or not 1 <= count <= 100 or not isinstance(listed, list) or len(listed) != count:
        raise GateError("publisher attempt history incomplete")
    attempts = [item for item in listed if isinstance(item, dict)
                and isinstance(item.get("display_title"), str)
                and item["display_title"].startswith(CREATE_RUN_NAME)]
    if (len(attempts) != 1 or attempts[0].get("id") != int(run_id)
            or attempts[0].get("event") != "workflow_dispatch"
            or attempts[0].get("head_sha") != host_sha
            or attempts[0].get("run_attempt") != 1):
        raise GateError("create already attempted or history differs")
    return {"source_run_id": source_id, "source_comment_id": comment_id,
            "publisher_run_id": int(run_id), "approval": authorization.decision_id}
