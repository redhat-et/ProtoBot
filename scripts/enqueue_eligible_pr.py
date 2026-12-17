#!/usr/bin/env python3
"""Unattended enqueue for eligible Fullsend implementation pull requests.

Related to issue #1181. Implements the contract in
``docs/architecture/ProtoBotV2.md`` ("Unattended merge for eligible Fullsend
implementation pull requests"): evaluate a pull request's eligibility for
unattended enqueue into the repository's merge queue, re-read from the
GitHub API at evaluation time, and (with ``--enqueue``) enqueue it through
the GraphQL ``enqueuePullRequest`` mutation. ``GH_TOKEN_READ`` (falling back
to ``GH_TOKEN``) authorizes the read calls; ``GH_TOKEN_ENQUEUE`` authorizes
only the enqueue mutation and is never used for reads.

Eligibility (all against the pull request's current head commit):

1. open, not draft, same-repository, base is the default branch
2. author is the configured Fullsend code agent bot
3. changed paths are Implementation-class only (split-gate classifier)
4. Fullsend review bot APPROVED on the head sha, and no reviewer's latest
   head-sha review is CHANGES_REQUESTED
5. ``ready-for-merge`` (or the configured label) is applied, with a
   timeline ``labeled`` event at or after the head commit date
6. the configured check (default ``CI Workflow - Success`` from the
   ``github-actions`` app) completed with conclusion ``success`` on the
   head sha

Fail closed: any verification or API error makes the pull request
ineligible. Without ``--enqueue`` the script never mutates anything. With
``--enqueue`` the pull request is enqueued only when fully eligible; an
already-queued pull request is reported as ``already_in_queue`` (exit 0, no
mutation). Exit codes: 0 eligible (and enqueued when ``--enqueue``), 1 not
eligible or any verification/API/mutation error, 2 usage error. One JSON
report object is printed on stdout; it never contains tokens. ``eligible``
reflects the final outcome: it is false when eligibility fails or the
enqueue step fails.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

EXIT_ELIGIBLE = 0
EXIT_INELIGIBLE = 1
EXIT_USAGE = 2

# Note: the task brief named validator/internal/splitgatecli, but that
# package is the library; the main package is validator/cmd/split-gate.
DEFAULT_SPLITGATE_CMD = "go run ./validator/cmd/split-gate"

PRECHECK_QUERY = (
    "query($owner: String!, $name: String!, $pr: Int!) { "
    "repository(owner: $owner, name: $name) { "
    "pullRequest(number: $pr) { isInMergeQueue } } }"
)
ENQUEUE_QUERY = (
    "mutation($pullRequestId: ID!, $expectedHeadOid: GitObjectID!) { "
    "enqueuePullRequest(input: {pullRequestId: $pullRequestId, "
    "expectedHeadOid: $expectedHeadOid}) { "
    "mergeQueueEntry { id state position } } }"
)


class GhError(Exception):
    """A GitHub read or the enqueue mutation failed (fail closed)."""


def redact(text: str) -> str:
    """Remove token values from *text* before it reaches a report or log."""
    for name in ("GH_TOKEN_READ", "GH_TOKEN", "GH_TOKEN_ENQUEUE"):
        value = os.environ.get(name, "")
        if value:
            text = text.replace(value, "***")
    return text


def parse_rfc3339(value: str) -> datetime | None:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def epoch_seconds(value: str) -> float:
    parsed = parse_rfc3339(value)
    return parsed.timestamp() if parsed else 0.0


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def dig(obj: object, *keys: str) -> object:
    current = obj
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def _graphql_error_message(errors: object) -> str:
    if not isinstance(errors, list):
        return redact(json.dumps(errors))
    messages = [
        str(entry.get("message", entry)) for entry in errors if isinstance(entry, dict)
    ]
    return redact("; ".join(messages) or json.dumps(errors))


def raise_on_graphql_errors(doc: object, what: str) -> None:
    errors = doc.get("errors") if isinstance(doc, dict) else None
    if errors:
        raise GhError(f"{what} failed: {_graphql_error_message(errors)}")


def config_from_env() -> dict[str, str]:
    return {
        "coder_login": os.environ.get("ENQUEUE_CODER_LOGIN", "fullsend-ai-coder[bot]"),
        "review_login": os.environ.get(
            "ENQUEUE_REVIEW_LOGIN", "fullsend-ai-review[bot]"
        ),
        "required_check": os.environ.get(
            "ENQUEUE_REQUIRED_CHECK", "CI Workflow - Success"
        ),
        "required_check_app": os.environ.get(
            "ENQUEUE_REQUIRED_CHECK_APP", "github-actions"
        ),
        "label": os.environ.get("ENQUEUE_LABEL", "ready-for-merge"),
        "splitgate_cmd": os.environ.get("ENQUEUE_SPLITGATE_CMD", DEFAULT_SPLITGATE_CMD),
    }


def gh_env(token: str | None, scrub_read: bool) -> dict[str, str]:
    env = dict(os.environ)
    if scrub_read:
        # The mutation call sees only its own token, never the read one.
        for name in ("GH_TOKEN", "GH_TOKEN_READ", "GH_TOKEN_ENQUEUE"):
            env.pop(name, None)
    if token:
        env["GH_TOKEN"] = token
    return env


def gh_run(
    args: list[str], token: str | None, scrub_read: bool = False
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["gh", *args],
            capture_output=True,
            text=True,
            check=False,
            env=gh_env(token, scrub_read),
        )
    except OSError as exc:
        raise GhError(f"gh CLI could not run: {redact(str(exc))}") from exc


def gh_json(
    args: list[str], token: str | None, what: str, scrub_read: bool = False
) -> object:
    proc = gh_run(args, token, scrub_read)
    if proc.returncode != 0:
        detail = redact(proc.stderr).strip()
        raise GhError(
            f"{what}: gh {redact(' '.join(args))} failed ({proc.returncode}): {detail}"
        )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GhError(f"{what}: gh returned invalid JSON: {exc}") from exc


def gh_json_pages(args: list[str], token: str | None, what: str) -> list[object]:
    proc = gh_run(args, token)
    if proc.returncode != 0:
        detail = redact(proc.stderr).strip()
        raise GhError(
            f"{what}: gh {redact(' '.join(args))} failed ({proc.returncode}): {detail}"
        )
    items: list[object] = []
    decoder = json.JSONDecoder()
    index = 0
    while index < len(proc.stdout):
        while index < len(proc.stdout) and proc.stdout[index] in " \t\r\n":
            index += 1
        if index >= len(proc.stdout):
            break
        try:
            value, end = decoder.raw_decode(proc.stdout, index)
        except json.JSONDecodeError as exc:
            raise GhError(f"{what}: gh returned invalid JSON: {exc}") from exc
        if not isinstance(value, list):
            raise GhError(f"{what}: gh api --paginate did not return a JSON array")
        items.extend(value)
        index = end
    return items


def split_repo(repo: str) -> tuple[str, str]:
    parts = repo.split("/")
    if len(parts) != 2 or not all(parts):
        raise GhError(f"repository {repo!r} is not in OWNER/NAME form")
    return parts[0], parts[1]


def resolve_repo(args: argparse.Namespace, token: str | None) -> str:
    if args.repo:
        return args.repo
    env_repo = os.environ.get("REPO", "").strip()
    if env_repo:
        return env_repo
    proc = gh_run(
        ["repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"], token
    )
    if proc.returncode != 0:
        raise GhError(
            f"repository resolution failed: gh repo view exited "
            f"{proc.returncode}: {redact(proc.stderr).strip()}"
        )
    repo = proc.stdout.strip()
    if not repo:
        raise GhError(
            "repository resolution failed: gh repo view returned an empty nameWithOwner"
        )
    return repo


def gather_context(repo: str, pr_number: int, token: str | None) -> dict[str, object]:
    pr = gh_json(["api", f"repos/{repo}/pulls/{pr_number}"], token, "pull request")
    if not isinstance(pr, dict):
        raise GhError("pull request: expected a JSON object")
    head_sha = str(dig(pr, "head", "sha") or "")
    if not head_sha:
        raise GhError("pull request: head sha is missing")
    repo_doc = gh_json(["api", f"repos/{repo}"], token, "repository")
    default_branch = (
        str(dig(repo_doc, "default_branch") or "") if isinstance(repo_doc, dict) else ""
    )
    if not default_branch:
        raise GhError("repository: default_branch is missing")
    return {"pr": pr, "head_sha": head_sha, "default_branch": default_branch}


def check_pr_basics(
    pr: dict[str, object], repo: str, default_branch: str, detail: dict[str, object]
) -> list[str]:
    head_repo = dig(pr, "head", "repo", "full_name")
    base_repo = dig(pr, "base", "repo", "full_name")
    base_ref = dig(pr, "base", "ref")
    detail["state"] = pr.get("state")
    detail["draft"] = bool(pr.get("draft"))
    detail["base_ref"] = base_ref
    detail["base_repo"] = base_repo
    detail["head_repo"] = head_repo
    reasons = []
    if pr.get("state") != "open":
        reasons.append(f"pull request state is {pr.get('state')!r}, not 'open'")
    if pr.get("draft"):
        reasons.append("pull request is a draft")
    if head_repo != repo or base_repo != repo:
        reasons.append(
            f"pull request is not same-repo (head {head_repo!r}, base {base_repo!r}, repo {repo!r})"
        )
    if base_ref != default_branch:
        reasons.append(
            f"pull request base ref is {base_ref!r}, not the default branch {default_branch!r}"
        )
    return reasons


def check_author(
    pr: dict[str, object], coder_login: str, detail: dict[str, object]
) -> list[str]:
    login = dig(pr, "user", "login")
    user_type = dig(pr, "user", "type")
    detail["author"] = {"login": login, "type": user_type}
    reasons = []
    if login != coder_login:
        reasons.append(f"pull request author is {login!r}, not {coder_login!r}")
    if user_type != "Bot":
        reasons.append(f"pull request author type is {user_type!r}, not 'Bot'")
    return reasons


def fetch_changed_paths(
    repo: str, default_branch: str, head_sha: str, token: str | None
) -> list[str]:
    # compare/<branch>...<sha> resolves the branch to its current tip at
    # call time, i.e. the CURRENT default-branch tip. A compare failure
    # means the diff cannot be classified safely.
    try:
        compare = gh_json(
            ["api", f"repos/{repo}/compare/{default_branch}...{head_sha}"],
            token,
            "compare",
        )
    except GhError as exc:
        raise GhError(f"diff cannot be classified safely ({exc})") from exc
    files = compare.get("files") if isinstance(compare, dict) else None
    if not isinstance(files, list):
        raise GhError(
            "diff cannot be classified safely (compare response is missing the files list)"
        )
    if len(files) >= 300:
        raise GhError("diff cannot be classified safely (compare reports >=300 files)")
    return _compare_file_paths(files)


def _compare_file_paths(files: list[object]) -> list[str]:
    paths: list[str] = []
    for entry in files:
        if not isinstance(entry, dict):
            raise GhError(
                "diff cannot be classified safely (compare file entry is not an object)"
            )
        filename = entry.get("filename")
        if not isinstance(filename, str) or not filename:
            raise GhError(
                "diff cannot be classified safely (compare file entry lacks a filename)"
            )
        paths.append(filename)
        previous = entry.get("previous_filename")
        if entry.get("status") == "renamed" and (
            not isinstance(previous, str) or not previous
        ):
            raise GhError(
                "diff cannot be classified safely (compare file entry lacks a previous_filename)"
            )
        if isinstance(previous, str) and previous:
            paths.append(previous)
    return paths


def parse_classification(doc: object) -> dict[str, list[str]]:
    node = doc.get("paths") if isinstance(doc, dict) else None
    if not isinstance(node, dict):
        raise GhError(
            "diff cannot be classified safely (classifier output is missing paths)"
        )
    result: dict[str, list[str]] = {}
    for key in ("specification", "process", "implementation"):
        value = node.get(key)
        if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
            raise GhError(
                f"diff cannot be classified safely (classifier paths.{key} is not a string list)"
            )
        result[key] = value
    return result


def classify_paths(paths: list[str], splitgate_cmd: str) -> dict[str, list[str]]:
    try:
        argv = shlex.split(splitgate_cmd)
    except ValueError as exc:
        raise GhError(
            f"diff cannot be classified safely (classifier command could not be parsed: {exc})"
        ) from exc
    if not argv:
        raise GhError(
            "diff cannot be classified safely (ENQUEUE_SPLITGATE_CMD is empty)"
        )
    for path in paths:
        argv += ["--paths", path]
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, check=False, cwd=REPO_ROOT
        )
    except OSError as exc:
        raise GhError(
            f"diff cannot be classified safely (classifier could not run: {redact(str(exc))})"
        ) from exc
    # Exit 0 (not mixed) and 1 (mixed) both print the classification document.
    if proc.returncode not in (0, 1):
        detail = redact(proc.stderr).strip()
        raise GhError(
            f"diff cannot be classified safely (classifier exited {proc.returncode}: {detail})"
        )
    try:
        doc = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise GhError(
            f"diff cannot be classified safely (classifier returned invalid JSON: {exc})"
        ) from exc
    return parse_classification(doc)


def _path_list(paths: list[str], limit: int = 10) -> str:
    shown = ", ".join(paths[:limit])
    if len(paths) > limit:
        shown += f", ... ({len(paths)} total)"
    return shown


def taxonomy_reasons(classification: dict[str, list[str]]) -> list[str]:
    reasons = []
    if classification["specification"]:
        reasons.append(
            "diff contains Specification-class paths: "
            + _path_list(classification["specification"])
        )
    if classification["process"]:
        reasons.append(
            "diff contains Process-class paths: "
            + _path_list(classification["process"])
        )
    if not classification["implementation"]:
        reasons.append(
            "diff has no Implementation-class paths (an empty diff is not eligible)"
        )
    return reasons


def classify_diff(
    repo: str,
    default_branch: str,
    head_sha: str,
    token: str | None,
    splitgate_cmd: str,
    detail: dict[str, object],
) -> list[str]:
    paths = fetch_changed_paths(repo, default_branch, head_sha, token)
    detail["changed_path_count"] = len(paths)
    if not paths:
        detail["classification"] = {
            "specification": [],
            "process": [],
            "implementation": [],
        }
        return ["the diff is empty (no changed paths); nothing is eligible"]
    classification = classify_paths(paths, splitgate_cmd)
    detail["classification"] = classification
    return taxonomy_reasons(classification)


# Only state-changing reviews count for both approval and blocking;
# COMMENTED, PENDING, DISMISSED, ... neither grant nor revoke anything.
STATE_CHANGING_REVIEW_STATES = frozenset({"APPROVED", "CHANGES_REQUESTED"})


def _review_login(review: dict[str, object]) -> str:
    login = dig(review, "user", "login")
    return str(login) if login else ""


def _review_instant(review: dict[str, object]) -> float:
    return epoch_seconds(str(review.get("submitted_at") or ""))


def _state_changing_head_reviews(
    reviews: list[object], head_sha: str
) -> list[dict[str, object]]:
    return [
        r
        for r in reviews
        if isinstance(r, dict)
        and r.get("commit_id") == head_sha
        and r.get("state") in STATE_CHANGING_REVIEW_STATES
    ]


def _latest_head_reviews(
    head_reviews: list[dict[str, object]],
) -> dict[str, dict[str, object]]:
    latest: dict[str, dict[str, object]] = {}
    for review in head_reviews:
        login = _review_login(review)
        if not login:
            continue
        current = latest.get(login)
        if current is None or _review_instant(review) >= _review_instant(current):
            latest[login] = review
    return latest


def check_reviews(
    reviews: list[object], head_sha: str, review_login: str, detail: dict[str, object]
) -> list[str]:
    head_reviews = [
        r for r in reviews if isinstance(r, dict) and r.get("commit_id") == head_sha
    ]
    state_changing = _state_changing_head_reviews(reviews, head_sha)
    latest = _latest_head_reviews(state_changing)
    bot_latest = latest.get(review_login)
    approved = bot_latest is not None and bot_latest.get("state") == "APPROVED"
    blocking = sorted(
        login
        for login, review in latest.items()
        if review.get("state") == "CHANGES_REQUESTED"
    )
    detail["reviews"] = {
        "head_sha_reviews": len(head_reviews),
        "approved_by_review_bot": approved,
        "blocking_reviewers": blocking,
    }
    reasons = []
    if not approved:
        reasons.append(
            f"no APPROVED review from {review_login} on the current head sha"
        )
    for login in blocking:
        reasons.append(f"latest head-sha review from {login} is CHANGES_REQUESTED")
    return reasons


def check_reviews_api(
    repo: str,
    pr_number: int,
    head_sha: str,
    token: str | None,
    review_login: str,
    detail: dict[str, object],
) -> list[str]:
    reviews = gh_json_pages(
        ["api", "--paginate", f"repos/{repo}/pulls/{pr_number}/reviews"],
        token,
        "reviews",
    )
    return check_reviews(reviews, head_sha, review_login, detail)


HEAD_CHANGE_EVENTS = frozenset(
    {"committed", "head_ref_force_pushed", "head_ref_restored", "head_ref_deleted"}
)


def _is_labeled_for(event: object, label: str) -> bool:
    return (
        isinstance(event, dict)
        and event.get("event") == "labeled"
        and dig(event, "label", "name") == label
    )


def _head_change_index(events: list[object]) -> int:
    latest = -1
    for index, event in enumerate(events):
        if isinstance(event, dict) and event.get("event") in HEAD_CHANGE_EVENTS:
            latest = index
    return latest


def _label_index(events: list[object], label: str) -> int:
    latest = -1
    for index, event in enumerate(events):
        if _is_labeled_for(event, label):
            latest = index
    return latest


def _last_label_time(events: list[object], label: str) -> datetime | None:
    latest: datetime | None = None
    for event in events:
        if not _is_labeled_for(event, label):
            continue
        instant = parse_rfc3339(str(event.get("created_at") or ""))
        if instant is not None and (latest is None or instant > latest):
            latest = instant
    return latest


def _freshness_reasons(head_change: int, label_index: int, label: str) -> list[str]:
    if head_change == -1:
        return ["timeline does not show the head push"]
    if label_index == -1:
        return [f"no timeline 'labeled' event for {label!r} found"]
    if label_index <= head_change:
        return [f"label {label!r} was applied before the current head push (stale)"]
    return []


def check_label(
    labels: list[object],
    events: list[object],
    label: str,
    head_date: datetime | None,
    detail: dict[str, object],
) -> list[str]:
    # Freshness is decided by timeline ordering (the label event must
    # come after the last head-changing event), never by wall-clock
    # timestamps: the committer date does not bound push time. The
    # timestamps are kept only as informational detail.
    names = [entry.get("name") for entry in labels if isinstance(entry, dict)]
    present = label in names
    head_change = _head_change_index(events)
    label_index = _label_index(events, label)
    detail["label"] = {
        "present": present,
        "latest_labeled_event": _iso(_last_label_time(events, label)),
        "head_commit_date": _iso(head_date),
        "head_change_event_index": head_change,
        "label_event_index": label_index,
    }
    reasons = []
    if not present:
        reasons.append(f"label {label!r} is not applied to the pull request")
    reasons += _freshness_reasons(head_change, label_index, label)
    return reasons


def check_label_api(
    repo: str,
    pr_number: int,
    head_sha: str,
    token: str | None,
    label: str,
    detail: dict[str, object],
) -> list[str]:
    labels = gh_json_pages(
        ["api", "--paginate", f"repos/{repo}/issues/{pr_number}/labels"],
        token,
        "labels",
    )
    commit = gh_json(["api", f"repos/{repo}/commits/{head_sha}"], token, "commit")
    head_date = parse_rfc3339(str(dig(commit, "commit", "committer", "date") or ""))
    events = gh_json_pages(
        ["api", "--paginate", f"repos/{repo}/issues/{pr_number}/timeline"],
        token,
        "timeline",
    )
    return check_label(labels, events, label, head_date, detail)


def check_required_check(
    runs: list[object], name: str, app: str, detail: dict[str, object]
) -> list[str]:
    matches = [
        run
        for run in runs
        if isinstance(run, dict)
        and run.get("name") == name
        and dig(run, "app", "slug") == app
    ]
    if not matches:
        detail["check"] = {"found": False}
        return [f"no {name!r} check run from app {app!r} on the current head sha"]

    def sort_key(run: dict[str, object]) -> tuple[float, float, float]:
        # created_at always advances on a re-run (GitHub sets it for every
        # check run); completed_at is absent on in-progress runs and would
        # otherwise let an older completed run beat a newer re-run.
        return (
            epoch_seconds(str(run.get("created_at") or "")),
            epoch_seconds(str(run.get("started_at") or "")),
            epoch_seconds(str(run.get("completed_at") or "")),
        )

    best = max(matches, key=sort_key)
    status, conclusion = best.get("status"), best.get("conclusion")
    detail["check"] = {
        "found": True,
        "status": status,
        "conclusion": conclusion,
        "completed_at": best.get("completed_at"),
        "started_at": best.get("started_at"),
        "app": app,
    }
    if status != "completed":
        return [f"required check {name!r} is not completed (status {status!r})"]
    if conclusion != "success":
        return [f"required check {name!r} concluded {conclusion!r}, not 'success'"]
    return []


def check_required_check_api(
    repo: str,
    head_sha: str,
    token: str | None,
    name: str,
    app: str,
    detail: dict[str, object],
) -> list[str]:
    # Server-side name filter: no page-size dependence. The evaluator
    # still filters by app slug and keeps most-recent-by-completed_at.
    filter_name = urllib.parse.quote(name, safe="")
    doc = gh_json(
        ["api", f"repos/{repo}/commits/{head_sha}/check-runs?check_name={filter_name}"],
        token,
        "check runs",
    )
    runs = doc.get("check_runs") if isinstance(doc, dict) else None
    if not isinstance(runs, list):
        raise GhError("check runs: response is missing the check_runs list")
    return check_required_check(runs, name, app, detail)


def run_enqueue(
    repo: str,
    pr_number: int,
    pr: dict[str, object],
    head_sha: str,
    read_token: str | None,
    detail: dict[str, object],
) -> tuple[bool, bool]:
    token = os.environ.get("GH_TOKEN_ENQUEUE")
    if not token:
        raise GhError(
            "GH_TOKEN_ENQUEUE is required with --enqueue; refusing to enqueue"
        )
    owner, name = split_repo(repo)
    precheck = gh_json(
        [
            "api",
            "graphql",
            "-f",
            f"query={PRECHECK_QUERY}",
            "-F",
            f"owner={owner}",
            "-F",
            f"name={name}",
            "-F",
            f"pr={pr_number}",
        ],
        read_token,
        "isInMergeQueue precheck",
    )
    raise_on_graphql_errors(precheck, "isInMergeQueue precheck")
    in_queue_value = dig(
        precheck, "data", "repository", "pullRequest", "isInMergeQueue"
    )
    if not isinstance(in_queue_value, bool):
        raise GhError(
            "isInMergeQueue precheck did not return a boolean; refusing to enqueue"
        )
    in_queue = in_queue_value
    detail["in_merge_queue"] = in_queue
    if in_queue:
        return True, False
    node_id = pr.get("node_id")
    if not node_id:
        raise GhError("pull request node_id is missing; cannot enqueue")
    response = gh_json(
        [
            "api",
            "graphql",
            "-f",
            f"query={ENQUEUE_QUERY}",
            "-F",
            f"pullRequestId={node_id}",
            "-F",
            f"expectedHeadOid={head_sha}",
        ],
        token,
        "enqueuePullRequest",
        scrub_read=True,
    )
    raise_on_graphql_errors(response, "enqueuePullRequest")
    entry = dig(response, "data", "enqueuePullRequest", "mergeQueueEntry")
    entry_id = entry.get("id") if isinstance(entry, dict) else None
    if not isinstance(entry_id, str) or not entry_id:
        raise GhError(
            "enqueue result inconclusive: no merge queue entry returned; "
            "verify queue state before retrying"
        )
    detail["merge_queue_entry"] = entry
    return False, True


def make_report(
    pr: int | None,
    head_sha: str,
    enqueued: bool,
    already_in_queue: bool,
    reasons: list[str],
    detail: dict[str, object],
) -> dict[str, object]:
    return {
        "pr": pr,
        "head_sha": head_sha,
        "eligible": not reasons,
        "enqueued": enqueued,
        "already_in_queue": already_in_queue,
        "reasons": list(reasons),
        "detail": detail,
    }


def evaluate(args: argparse.Namespace) -> tuple[dict[str, object], int]:
    cfg = config_from_env()
    token_read = os.environ.get("GH_TOKEN_READ") or os.environ.get("GH_TOKEN")
    detail: dict[str, object] = {}
    reasons: list[str] = []
    try:
        repo = resolve_repo(args, token_read)
    except GhError as exc:
        return make_report(
            args.pr, "", False, False, [str(exc)], detail
        ), EXIT_INELIGIBLE
    detail["repo"] = repo
    try:
        context = gather_context(repo, args.pr, token_read)
    except GhError as exc:
        return make_report(
            args.pr, "", False, False, [str(exc)], detail
        ), EXIT_INELIGIBLE
    pr = context["pr"]
    head_sha = str(context["head_sha"])
    default_branch = str(context["default_branch"])
    detail["default_branch"] = default_branch
    reasons += check_pr_basics(pr, repo, default_branch, detail)
    reasons += check_author(pr, cfg["coder_login"], detail)
    try:
        reasons += classify_diff(
            repo, default_branch, head_sha, token_read, cfg["splitgate_cmd"], detail
        )
        reasons += check_reviews_api(
            repo, args.pr, head_sha, token_read, cfg["review_login"], detail
        )
        reasons += check_label_api(
            repo, args.pr, head_sha, token_read, cfg["label"], detail
        )
        reasons += check_required_check_api(
            repo,
            head_sha,
            token_read,
            cfg["required_check"],
            cfg["required_check_app"],
            detail,
        )
    except GhError as exc:
        reasons.append(str(exc))
    enqueued, already_in_queue = False, False
    if args.enqueue and not reasons:
        try:
            already_in_queue, enqueued = run_enqueue(
                repo, args.pr, pr, head_sha, token_read, detail
            )
        except GhError as exc:
            reasons.append(str(exc))
    return make_report(
        args.pr, head_sha, enqueued, already_in_queue, reasons, detail
    ), (EXIT_ELIGIBLE if not reasons else EXIT_INELIGIBLE)


class UsageParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        report = make_report(None, "", False, False, [f"usage error: {message}"], {})
        print(json.dumps(report))
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


def main(argv: list[str] | None = None) -> int:
    parser = UsageParser(
        description="Report (and optionally enqueue) a Fullsend implementation pull request "
        "eligible for unattended merge. Fail closed: any error makes the pull request ineligible."
    )
    parser.add_argument("--pr", type=int, required=True, help="pull request number")
    parser.add_argument("--repo", help="OWNER/NAME (default: $REPO, else gh repo view)")
    parser.add_argument(
        "--enqueue",
        action="store_true",
        help="enqueue the pull request into the merge queue when eligible",
    )
    args = parser.parse_args(argv)
    report, exit_code = evaluate(args)
    print(json.dumps(report))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
