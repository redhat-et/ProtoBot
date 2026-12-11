#!/usr/bin/env python3
"""Route conflicted agent pull requests to a human (issue #755).

Every open pull request whose head branch starts with ``agent/`` and whose
head repository is this repository gets a defined next step when it conflicts
with its base branch. The script labels the pull request, posts one comment
per (head SHA, base SHA) pair, and keeps the labels tidy when the pull
request becomes mergeable again. A human then rebases the pull request with
the ``rebase-pr`` procedure.

On the success path for an actionable pull request the script also requests
a fix run through ``conflict-dispatch.yaml`` when the environment provides a
dispatch token (issue #880). The request fires only for a pull request whose
``mergeable`` is ``CONFLICTING``; a merge-commit-only actionable pull request
gets labels and the router comment but no dispatch, because the dispatch
workflow re-checks and would skip. The request is a ``workflow_dispatch`` call
made with a scoped GitHub App token, never with ``GITHUB_TOKEN``. The script
never patches code itself.

GitHub computes ``mergeable`` asynchronously, and an "Update branch" merge
commit can leave an agent branch that still merges cleanly but holds a merge
commit that is not in the base branch. The script therefore acts on two
conditions, not on ``mergeable`` alone:

* ``mergeable`` is ``CONFLICTING``, or
* the pull request holds a commit with more than one parent.

``mergeable`` reported as ``UNKNOWN`` or null means GitHub has not computed
the value yet. The script takes no label or comment action for that pull
request and leaves any existing ``merge-conflict`` label in place. The
commits endpoint is read only when ``mergeable`` is ``MERGEABLE``, so a
conflicting pull request stays actionable when that endpoint fails. When the
endpoint reports 250 commits and no merge commit, the script cannot tell,
and a ``MERGEABLE`` pull request takes no action and keeps any existing
``merge-conflict`` label. The
script also skips a pull request whose view reports any state other than
``OPEN``, so a scan cannot relabel a pull request that closed after the
list fetch.

Comment posts are idempotent. The marker
``<!-- protobot:conflict-router:<head-sha>:<base-sha> -->`` ties a comment to
one (head SHA, base SHA) pair, so a repeated run posts no second comment when
a comment authored by the router itself (``github-actions[bot]``) already
carries the marker. A new base SHA produces a new marker and therefore a new
comment. A user or bot that quotes the marker does not suppress the post.

The dispatch request is also idempotent. The marker
``<!-- protobot:conflict-dispatch:<head-sha>:<base-sha> -->`` ties a dispatch
request to one (head SHA, base SHA) pair, posted as ``github-actions[bot]``
after a successful dispatch call. A repeated run posts no second dispatch
for a pair that already carries the marker. The request is skipped when the
pull request holds ``FIX_HANDOFF_CAP`` or more Bot-authored handoff comments
(default 3) or when a Bot-authored fullsend status comment on the pull
request has not reached the terminal state (an in-flight agent run,
including a comment-triggered ``/fs-fix`` run, which carries
``head_branch: main``) or when the run probes find an active
``conflict-dispatch.yaml`` run for the pull request or an active
``fullsend.yaml`` run on the head branch. A missing dispatch token
disables the request entirely; labeling and commenting then behave exactly
as before.

The ``merge-conflict`` label is created at most once per scan. Labels that
the pull request already has are not applied again. A base branch name that
fails the ref-name check ``[A-Za-z0-9._/-]+`` is omitted from the comment;
the base SHA is always included.

On ``EVENT_NAME=pull_request`` and ``EVENT_ACTION=closed`` the script only
removes a stale ``merge-conflict`` label from the closed pull request. It
applies the same scope as the scan: the head branch must start with
``agent/`` and the head repository must be this repository. It does not
scan open pull requests.

Environment inputs:

``GH_TOKEN``
    Token for the ``gh`` CLI. Required. The value is never printed; it is
    redacted from error output.
``GH_REPO``
    Repository in ``owner/repo`` form. Required.
``EVENT_NAME``
    Name of the event that started the run, for example ``push``,
    ``schedule``, or ``pull_request``. Optional.
``EVENT_ACTION``
    Action for the event, for example ``synchronize`` or ``closed``.
    Optional.
``EVENT_PR``
    Pull request number for a ``pull_request`` event. Optional.
``DISPATCH_TOKEN``
    Token for the dispatch API call, scoped to ``actions: write``,
    ``issues: write``, ``pull-requests: write``, and ``contents: read``.
    Optional. When unset, no fix run is requested and everything else is
    unchanged. The value is never printed; it is redacted from error
    output.
``FIX_HANDOFF_CAP``
    Handoff comment count at which the fix run is not requested. Defaults
    to 3. Must be a plain positive integer at most 1000; any other value
    is an error and no fix run is requested.

The script uses only the ``gh`` CLI and the Python standard library. It
parses JSON in Python. Individual pull requests are read with
``gh pr view --json``; ``mergeable``, ``headRefOid``, ``baseRefOid``,
``baseRefName``, and ``labels`` come from that command. ``gh api --paginate``
emits one JSON array per page, concatenated, and the parser accepts that
stream.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field

ROUTER_AUTHOR = "github-actions[bot]"

MERGE_CONFLICT_LABEL = "merge-conflict"
NEEDS_HUMAN_LABEL = "needs-human"
MERGE_CONFLICT_COLOR = "B60205"
MERGE_CONFLICT_DESCRIPTION = "Pull request conflicts with its base branch"
MARKER_PREFIX = "<!-- protobot:conflict-router:"
SHA_RE = re.compile(r"[0-9a-f]{40}")
BASE_REF_RE = re.compile(r"[A-Za-z0-9._/-]+")
REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
PR_NUMBER_RE = re.compile(r"[0-9]+")


@dataclass
class _Summary:
    """Counts and errors for one run, printed at the end."""

    checked: int = 0
    labelled: int = 0
    commented: int = 0
    unlabelled: int = 0
    dispatched: int = 0
    errors: list[str] = field(default_factory=list)


class GhError(Exception):
    """A ``gh`` command failed."""


class _LabelEnsurer:
    """Create the ``merge-conflict`` label at most once per scan."""

    def __init__(self) -> None:
        self._attempted = False

    def ensure(self, repo: str) -> None:
        if self._attempted:
            return
        # Cache only a success. A failure raises and is retried by the next
        # pull request that needs the label.
        _ensure_merge_conflict_label(repo)
        self._attempted = True


def _redact(text: str) -> str:
    """Remove the token values from *text* before it is printed."""
    for name in ("GH_TOKEN", "DISPATCH_TOKEN"):
        token = os.environ.get(name, "")
        if token:
            text = text.replace(token, "***")
    return text


PR_VIEW_FIELDS = "mergeable,headRefOid,baseRefOid,baseRefName,labels,state"

DISPATCH_MARKER_PREFIX = "<!-- protobot:conflict-dispatch:"
FIX_HANDOFF_MARKER = "<!-- protobot:fix-handoff -->"
AGENT_STATUS_MARKER_PREFIX = "<!-- fullsend:agent-status:"
STATUS_TERMINAL_MARKER = "<!-- fullsend:status:terminal -->"
FIX_HANDOFF_CAP_RE = re.compile(r"[1-9][0-9]*")


def _gh_run(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Run ``gh`` with *args* and return the completed process."""
    return subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _gh(args: list[str]) -> str:
    """Run ``gh`` with *args* and return stdout.

    Raise ``GhError`` with the redacted stderr on failure.
    """
    proc = _gh_run(args)
    if proc.returncode != 0:
        command = _redact(" ".join(["gh", *args]))
        message = _redact(proc.stderr).strip()
        raise GhError(f"{command} failed ({proc.returncode}): {message}")
    return proc.stdout


def _gh_json(args: list[str]) -> object:
    """Run ``gh`` and parse stdout as one JSON value."""
    text = _gh(args)
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise GhError(f"gh returned invalid JSON: {exc}") from exc


def _gh_json_array_stream(args: list[str]) -> list[object]:
    """Run ``gh api --paginate`` and parse the concatenated page arrays."""
    text = _gh(args)
    items: list[object] = []
    decoder = json.JSONDecoder()
    index = 0
    while index < len(text):
        while index < len(text) and text[index] in " \t\r\n":
            index += 1
        if index >= len(text):
            break
        try:
            value, end = decoder.raw_decode(text, index)
        except json.JSONDecodeError as exc:
            raise GhError(f"gh returned invalid JSON: {exc}") from exc
        if not isinstance(value, list):
            raise GhError("gh api --paginate did not return a JSON array")
        items.extend(value)
        index = end
    return items


def _label_names(detail: object) -> list[str]:
    """Return the label names from a pull request detail payload."""
    if not isinstance(detail, dict):
        raise GhError("pull request detail is not a JSON object")
    labels = detail.get("labels") or []
    names: list[str] = []
    for label in labels:
        if isinstance(label, dict) and isinstance(label.get("name"), str):
            names.append(label["name"])
    return names


def _parse_pr_detail(detail: object) -> tuple[object, str, str, str | None, list[str]]:
    """Validate a ``gh pr view`` payload and return the parsed fields.

    Return ``(mergeable, head_sha, base_sha, base_ref, labels)``. A base ref
    that fails the ref-name check is omitted; the base SHA is always kept.
    Raise ``GhError`` when the payload is unusable.
    """
    if not isinstance(detail, dict):
        raise GhError("pull request view is not a JSON object")
    mergeable = detail.get("mergeable")
    head_sha = _validate_sha(detail.get("headRefOid"), "head sha")
    base_sha = _validate_sha(detail.get("baseRefOid"), "base sha")
    base_ref_raw = detail.get("baseRefName")
    if not isinstance(base_ref_raw, str) or not base_ref_raw:
        raise GhError("pull request view has no 'baseRefName'")
    # A ref name can break Markdown or mention users. Omit anything that
    # is not a plain ref; the base SHA is enough for the comment.
    base_ref = base_ref_raw if BASE_REF_RE.fullmatch(base_ref_raw) else None
    labels = _label_names(detail)
    return mergeable, head_sha, base_sha, base_ref, labels


def _classify(mergeable: object, merge_commit: bool | None) -> str:
    """Classify the merge state. Return ``action``, ``clean``, or ``unknown``.

    A ``MERGEABLE`` pull request at the commits endpoint cap
    (``merge_commit`` is ``None``) is ``unknown``. It takes no action and
    keeps any existing ``merge-conflict`` label.
    """
    if mergeable == "CONFLICTING" or merge_commit is True:
        return "action"
    if mergeable == "MERGEABLE" and merge_commit is False:
        return "clean"
    return "unknown"


def _validate_sha(value: object, name: str) -> str:
    if not isinstance(value, str) or SHA_RE.fullmatch(value) is None:
        raise GhError(f"{name} is not a 40-character lowercase hex SHA")
    return value


def _marker(prefix: str, head_sha: str, base_sha: str) -> str:
    return f"{prefix}{head_sha}:{base_sha} -->"


def _comment_body(
    marker: str,
    base_ref: str | None,
    base_sha: str,
    conflicting: bool,
    merge_commit: bool,
) -> str:
    """Build the comment body.

    Short sentences, active voice, one action per sentence. The body does not
    name conflicting files, because the script runs no git probe. A base ref
    that fails the ref-name check is omitted; the base SHA is always kept.
    """
    lines = [marker]
    if base_ref is not None:
        lines.append(f"Base branch: `{base_ref}` at `{base_sha}`.")
    else:
        lines.append(f"Base commit: `{base_sha}`.")
    if conflicting:
        lines.append("This pull request conflicts with the base branch.")
    if merge_commit:
        lines.append("The branch holds a merge commit that is not in the base branch.")
    if base_ref is not None:
        lines.append(
            f"A human must rebase this pull request onto `{base_ref}`"
            " and push the rebased branch."
        )
    else:
        lines.append(
            "A human must rebase this pull request onto the base branch"
            " and push the rebased branch."
        )
    lines.append("Follow the `rebase-pr` procedure.")
    return "\n".join(lines) + "\n"


def _ensure_merge_conflict_label(repo: str) -> None:
    """Create the ``merge-conflict`` label when it does not exist.

    Tolerate only the "already exists" failure. Any other failure is an
    error.
    """
    args = [
        "label",
        "create",
        MERGE_CONFLICT_LABEL,
        "--repo",
        repo,
        "--color",
        MERGE_CONFLICT_COLOR,
        "--description",
        MERGE_CONFLICT_DESCRIPTION,
    ]
    proc = _gh_run(args)
    if proc.returncode == 0:
        return
    stderr = _redact(proc.stderr)
    if "already exists" in stderr.lower():
        return
    command = _redact(" ".join(["gh", *args]))
    raise GhError(f"{command} failed ({proc.returncode}): {stderr.strip()}")


def _add_labels(repo: str, number: int, labels: str) -> None:
    _gh(["pr", "edit", str(number), "--repo", repo, "--add-label", labels])


def _remove_label(repo: str, number: int, label: str) -> None:
    _gh(["pr", "edit", str(number), "--repo", repo, "--remove-label", label])


def _has_merge_commit(repo: str, number: int) -> bool | None:
    # GitHub caps this endpoint at 250 commits. A pull request with more
    # commits can hide a later merge commit. The CONFLICTING state and the
    # wrapper's merge-commit refusal still cover the common cases.
    commits = _gh_json_array_stream(
        ["api", "--paginate", f"repos/{repo}/pulls/{number}/commits?per_page=100"]
    )
    for commit in commits:
        if not isinstance(commit, dict):
            continue
        parents = commit.get("parents") or []
        if len(parents) > 1:
            return True
    if len(commits) >= 250:
        return None
    return False


def _post_comment(repo: str, number: int, body: str) -> None:
    """Post *body* as an issue comment on the pull request."""
    _gh(
        [
            "api",
            "-X",
            "POST",
            f"repos/{repo}/issues/{number}/comments",
            "-f",
            f"body={body}",
        ]
    )


def _comment_bodies(repo: str, number: int) -> list[tuple[str, str, str | None]]:
    """Return ``(author login, body, author type)`` for each comment."""
    comments = _gh_json_array_stream(
        ["api", "--paginate", f"repos/{repo}/issues/{number}/comments?per_page=100"]
    )
    bodies: list[tuple[str, str, str | None]] = []
    for comment in comments:
        if not isinstance(comment, dict):
            continue
        user = comment.get("user")
        login = user.get("login") if isinstance(user, dict) else None
        user_type = user.get("type") if isinstance(user, dict) else None
        body = comment.get("body")
        if isinstance(login, str) and isinstance(body, str):
            bodies.append(
                (login, body, user_type if isinstance(user_type, str) else None)
            )
    return bodies


def _handoff_cap() -> int:
    """Return the configured handoff cap. Raise ``GhError`` on bad input."""
    raw = os.environ.get("FIX_HANDOFF_CAP", "")
    if raw == "":
        return 3
    if FIX_HANDOFF_CAP_RE.fullmatch(raw) is None:
        raise GhError("FIX_HANDOFF_CAP must be a plain positive integer")
    cap = int(raw)
    if cap > 1000:
        raise GhError("FIX_HANDOFF_CAP must be at most 1000")
    return cap


def _count_handoff_comments(comments: list[tuple[str, str, str | None]]) -> int:
    """Count Bot-authored comments whose body carries the fix handoff marker."""
    return sum(
        1
        for _, body, user_type in comments
        if user_type == "Bot" and body.startswith(FIX_HANDOFF_MARKER)
    )


def _has_active_status_run(comments: list[tuple[str, str, str | None]]) -> bool:
    """Return ``True`` when a Bot-authored fullsend status comment is not terminal.

    Fullsend posts one status comment per agent run when the run starts,
    marked with ``AGENT_STATUS_MARKER_PREFIX``. On completion it usually
    edits that comment in place to add ``STATUS_TERMINAL_MARKER``; when
    other discussion has pushed the start comment down the timeline, it
    posts the completion as a new comment and the post-job reconciler
    marks the start comment terminal at job end. A non-terminal Bot
    status comment therefore means a run is in flight, whatever the
    event that triggered it; a comment-triggered ``/fs-fix`` run
    carries ``head_branch: main`` and is invisible to the
    ``--branch`` probe. A human comment quoting the markers does not
    count. A non-terminal comment that stays after its run ended is an
    orphan the reconciler did not reach.
    """
    return any(
        user_type == "Bot"
        and AGENT_STATUS_MARKER_PREFIX in body
        and STATUS_TERMINAL_MARKER not in body
        for _, body, user_type in comments
    )


def _has_dispatch_marker(
    comments: list[tuple[str, str, str | None]], head_sha: str, base_sha: str
) -> bool:
    marker = _marker(DISPATCH_MARKER_PREFIX, head_sha, base_sha)
    return any(login == ROUTER_AUTHOR and marker in body for login, body, _ in comments)


def _parse_run_list(
    workflow: str, proc: subprocess.CompletedProcess[str], context: str
) -> list[object] | None:
    """Return the run list from a failed or malformed probe, or ``None``."""
    if proc.returncode != 0:
        print(
            f"conflict-router: warning: cannot list {workflow} runs"
            f"{context}; not dispatching",
            file=sys.stderr,
        )
        return None
    try:
        runs = json.loads(proc.stdout)
    except json.JSONDecodeError:
        print(
            f"conflict-router: warning: {workflow} run list{context}"
            " is not JSON; not dispatching",
            file=sys.stderr,
        )
        return None
    if not isinstance(runs, list):
        print(
            f"conflict-router: warning: {workflow} run list{context}"
            " is not an array; not dispatching",
            file=sys.stderr,
        )
        return None
    return runs


def _has_active_fix_run(repo: str, head_ref: str, pr_number: int) -> bool | None:
    """Return ``True`` when an active fix run exists for the pull request.

    A ``workflow_dispatch`` run carries ``head_branch: main``, so the
    ``conflict-dispatch.yaml`` probe lists the queued and in-progress
    runs (up to 20 each) matched by run name instead of the branch
    (``conflict-dispatch #<number>``, set by the caller workflow's
    ``run-name``). ``pull_request``-triggered ``fullsend.yaml`` runs carry
    the head branch, so the ``--branch`` probe stays valid for them.
    Comment-triggered ``/fs-fix`` runs are invisible to both probes;
    the caller checks ``_has_active_status_run`` for them first.
    Return ``None`` when the lookup fails; the caller fails closed and
    does not dispatch.
    """
    want = f"conflict-dispatch #{pr_number}"
    for status in ("queued", "in_progress"):
        proc = _gh_run(
            [
                "run",
                "list",
                "--repo",
                repo,
                "--workflow",
                "conflict-dispatch.yaml",
                "--status",
                status,
                "--limit",
                "20",
                "--json",
                "databaseId,displayTitle,status",
            ]
        )
        runs = _parse_run_list("conflict-dispatch.yaml", proc, "")
        if runs is None:
            return None
        for run in runs:
            if not isinstance(run, dict):
                continue
            if run.get("displayTitle") == want and run.get("status") in (
                "queued",
                "in_progress",
            ):
                return True
    for status in ("queued", "in_progress"):
        proc = _gh_run(
            [
                "run",
                "list",
                "--repo",
                repo,
                "--workflow",
                "fullsend.yaml",
                "--branch",
                head_ref,
                "--status",
                status,
                "--json",
                "status",
            ]
        )
        runs = _parse_run_list("fullsend.yaml", proc, f" on {head_ref}")
        if runs is None:
            return None
        if runs:
            return True
    return False


def _request_fix_run(
    repo: str,
    pr_number: int,
    head_ref: str,
    head_sha: str,
    base_sha: str,
    mergeable: str,
    comments: list[tuple[str, str, str | None]],
) -> bool:
    """Ask the dispatch workflow to start a fix run for the pull request.

    Return ``True`` when the dispatch was requested. Return ``False`` when it
    is disabled or skipped. Raise ``GhError`` when the dispatch API call or
    the marker comment fails; the caller counts that as an error.

    The request fires only for a pull request whose ``mergeable`` is
    ``CONFLICTING``. Any other mergeable state prints a notice and returns
    ``False`` before any API call or comment fetch; the caller passes the
    comments it already fetched for the run.
    """
    if mergeable != "CONFLICTING":
        print(
            f"conflict-router: pull request #{pr_number} is not CONFLICTING;"
            " not requesting a fix run"
        )
        return False
    dispatch_token = os.environ.get("DISPATCH_TOKEN", "")
    if not dispatch_token:
        print("conflict-router: DISPATCH_TOKEN not set; not requesting a fix run")
        return False
    if _has_dispatch_marker(comments, head_sha, base_sha):
        return False
    if _count_handoff_comments(comments) >= _handoff_cap():
        return False
    if _has_active_status_run(comments):
        print(
            f"conflict-router: a non-terminal fullsend status comment exists"
            f" on pull request #{pr_number}; not dispatching"
        )
        return False
    if _has_active_fix_run(repo, head_ref, pr_number) is not False:
        return False
    payload = json.dumps(
        {"ref": "refs/heads/main", "inputs": {"pr_number": str(pr_number)}}
    )
    proc = subprocess.run(
        [
            "gh",
            "api",
            "-X",
            "POST",
            f"repos/{repo}/actions/workflows/conflict-dispatch.yaml/dispatches",
            "--input",
            "-",
        ],
        input=payload,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "GH_TOKEN": dispatch_token},
    )
    if proc.returncode != 0:
        command = (
            f"gh api -X POST repos/{repo}"
            "/actions/workflows/conflict-dispatch.yaml/dispatches"
        )
        raise GhError(
            f"{command} failed ({proc.returncode}): {_redact(proc.stderr).strip()}"
        )
    body = (
        f"{_marker(DISPATCH_MARKER_PREFIX, head_sha, base_sha)} Fix run dispatch"
        " requested by the conflict router (a request, not a guarantee that a"
        " run started; see the dispatch workflow for the outcome)."
        " The branch-sync pre-script blocks governed-path conflicts."
    )
    # The marker is the only record of the request; retry the post once
    # before failing the run.
    try:
        _post_comment(repo, pr_number, body)
    except GhError:
        _post_comment(repo, pr_number, body)
    return True


def _request_dispatch(
    summary: _Summary,
    repo: str,
    number: int,
    head_ref: str,
    head_sha: str,
    base_sha: str,
    mergeable: str,
    comments: list[tuple[str, str, str | None]],
) -> None:
    """Request a fix run for the pull request and account for it in *summary*."""
    try:
        dispatched = _request_fix_run(
            repo, number, head_ref, head_sha, base_sha, mergeable, comments
        )
    except GhError as exc:
        summary.errors.append(f"pull request #{number}: dispatch: {exc}")
    else:
        summary.dispatched += int(dispatched)


def _apply_actionable_labels(
    repo: str,
    number: int,
    present: set[str],
    labels_ensurer: _LabelEnsurer,
) -> bool:
    """Apply the missing ``merge-conflict``/``needs-human`` labels.

    Apply only the labels that the pull request lacks. Return ``True``
    when labels were applied.
    """
    missing = [
        name
        for name in (MERGE_CONFLICT_LABEL, NEEDS_HUMAN_LABEL)
        if name not in present
    ]
    if not missing:
        return False
    labels_ensurer.ensure(repo)
    _add_labels(repo, number, ",".join(missing))
    return True


def _process_actionable(
    repo: str,
    number: int,
    head_sha: str,
    base_ref: str | None,
    base_sha: str,
    conflicting: bool,
    merge_commit: bool,
    comments: list[tuple[str, str, str | None]],
) -> bool:
    """Post the marker comment unless the pull request already carries it.

    Contract: the caller applies the labels and fetches the comment list
    exactly once before calling this function; this function only performs
    the comment-marker deduplication and the post. Return ``True`` when a
    comment was posted, ``False`` when a router-authored comment already
    carries the marker.
    """
    marker = _marker(MARKER_PREFIX, head_sha, base_sha)
    if any(login == ROUTER_AUTHOR and marker in body for login, body, _ in comments):
        return False
    body = _comment_body(marker, base_ref, base_sha, conflicting, merge_commit)
    _post_comment(repo, number, body)
    return True


def _head_ref(pr: object) -> str:
    """Return the head ref from a scan entry, or ``""`` when it is missing.

    The scan validates ``head.ref`` to a string starting with ``agent/``.
    """
    head = pr.get("head") if isinstance(pr, dict) else None
    ref = head.get("ref") if isinstance(head, dict) else None
    return ref if isinstance(ref, str) else ""


def _detect_merge_commit(mergeable: object, repo: str, number: int) -> bool | None:
    """Probe the commits endpoint for a merge commit.

    Return ``False`` for a non-``MERGEABLE`` pull request; the probe only
    runs when GitHub reports the branch as mergeable.
    """
    if mergeable == "MERGEABLE":
        return _has_merge_commit(repo, number)
    return False


def _drop_stale_merge_conflict_label(
    repo: str, number: int, labels: list[str], summary: _Summary
) -> None:
    """Remove a stale ``merge-conflict`` label from a clean pull request."""
    if MERGE_CONFLICT_LABEL not in labels:
        return
    _remove_label(repo, number, MERGE_CONFLICT_LABEL)
    summary.unlabelled += 1


def _process_open_pull_request(
    repo: str, summary: _Summary, pr: object, labels_ensurer: _LabelEnsurer
) -> None:
    """Route one open agent pull request. Record errors in *summary*."""
    number: object = None
    try:
        if not isinstance(pr, dict):
            raise GhError("open pull request entry is not a JSON object")
        number = pr.get("number")
        if not isinstance(number, int):
            raise GhError("open pull request entry has no integer 'number'")
        summary.checked += 1
        detail = _gh_json(
            ["pr", "view", str(number), "--repo", repo, "--json", PR_VIEW_FIELDS]
        )
        if not isinstance(detail, dict):
            raise GhError("pull request view is not a JSON object")
        if detail.get("state") != "OPEN":
            # The pull request closed after the list fetch. Take no action.
            return
        if detail.get("mergeable") in (None, "UNKNOWN"):
            # GitHub has not computed the value yet. Take no action.
            return
        mergeable, head_sha, base_sha, base_ref, labels = _parse_pr_detail(detail)
        head_ref = _head_ref(pr)
        merge_commit = _detect_merge_commit(mergeable, repo, number)
        decision = _classify(mergeable, merge_commit)
        if decision == "action":
            labelled = _apply_actionable_labels(
                repo, number, set(labels), labels_ensurer
            )
            summary.labelled += int(labelled)
            comments = _comment_bodies(repo, number)
            commented = _process_actionable(
                repo,
                number,
                head_sha,
                base_ref,
                base_sha,
                mergeable == "CONFLICTING",
                merge_commit,
                comments,
            )
            summary.commented += int(commented)
            _request_dispatch(
                summary,
                repo,
                number,
                head_ref,
                head_sha,
                base_sha,
                mergeable if isinstance(mergeable, str) else "",
                comments,
            )
            return
        if decision == "clean":
            _drop_stale_merge_conflict_label(repo, number, labels, summary)
    except GhError as exc:
        summary.errors.append(f"pull request #{number}: {exc}")


def _scan_open_pull_requests(repo: str, summary: _Summary) -> None:
    prs = _gh_json_array_stream(
        ["api", "--paginate", f"repos/{repo}/pulls?state=open&per_page=100"]
    )
    labels_ensurer = _LabelEnsurer()
    for pr in prs:
        head = pr.get("head") if isinstance(pr, dict) else None
        ref = head.get("ref") if isinstance(head, dict) else None
        head_repo = head.get("repo") if isinstance(head, dict) else None
        head_full_name = (
            head_repo.get("full_name") if isinstance(head_repo, dict) else None
        )
        if not isinstance(ref, str) or not ref.startswith("agent/"):
            # Not an agent branch. Ignore.
            continue
        # Skip fork pull requests. A missing head repository skips too.
        if not isinstance(head_full_name, str):
            continue
        if head_full_name.lower() != repo.lower():
            continue
        _process_open_pull_request(repo, summary, pr, labels_ensurer)


def _handle_closed_pull_request(repo: str, summary: _Summary, number_raw: str) -> None:
    if PR_NUMBER_RE.fullmatch(number_raw) is None:
        raise GhError("EVENT_PR is not a plain pull request number")
    number = int(number_raw)
    summary.checked += 1
    detail = _gh_json(
        [
            "pr",
            "view",
            str(number),
            "--repo",
            repo,
            "--json",
            "labels,headRefName,isCrossRepository,state",
        ]
    )
    if not isinstance(detail, dict):
        raise GhError("pull request view is not a JSON object")
    if detail.get("state") == "OPEN":
        # The pull request reopened while the job was queued. Take no action.
        return
    head_ref = detail.get("headRefName")
    if not isinstance(head_ref, str) or not head_ref.startswith("agent/"):
        # Not an agent branch. Take no action.
        return
    if detail.get("isCrossRepository") is not False:
        # Fork pull request. Take no action.
        return
    labels = _label_names(detail)
    if MERGE_CONFLICT_LABEL in labels:
        _remove_label(repo, number, MERGE_CONFLICT_LABEL)
        summary.unlabelled += 1


def _print_summary(summary: _Summary) -> None:
    print(
        "conflict-router:"
        f" checked={summary.checked}"
        f" labelled={summary.labelled}"
        f" commented={summary.commented}"
        f" unlabelled={summary.unlabelled}"
        f" dispatched={summary.dispatched}"
    )


def main() -> int:
    """Route conflicting agent pull requests. Return the exit code."""
    token = os.environ.get("GH_TOKEN")
    if not token:
        print("conflict-router: GH_TOKEN is required", file=sys.stderr)
        return 1
    repo = os.environ.get("GH_REPO", "")
    if REPO_RE.fullmatch(repo) is None:
        print("conflict-router: GH_REPO must be in 'owner/repo' form", file=sys.stderr)
        return 1

    summary = _Summary()
    event_name = os.environ.get("EVENT_NAME", "")
    event_action = os.environ.get("EVENT_ACTION", "")

    try:
        if event_name == "pull_request" and event_action == "closed":
            event_pr = os.environ.get("EVENT_PR", "")
            if not event_pr:
                raise GhError("EVENT_PR is required for a closed pull_request event")
            _handle_closed_pull_request(repo, summary, event_pr)
        else:
            _scan_open_pull_requests(repo, summary)
    except GhError as exc:
        summary.errors.append(str(exc))

    _print_summary(summary)
    if summary.errors:
        for error in summary.errors:
            print(f"conflict-router: error: {_redact(error)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
