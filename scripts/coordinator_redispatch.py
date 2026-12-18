#!/usr/bin/env python3
"""Deterministic run-outcome classification, bounded re-dispatch, retry
marker persistence, and escalation for the trusted coordinator.

Architecture.md, "Re-dispatch and escalation" (REQ-COORD-00037 through
REQ-COORD-00043, REQ-COORD-00046), describes the coordinator's recovery
path for a dispatched coder run on an `assignment-active` managed issue:
classify the run's outcome, bound automatic re-dispatch by a per-bucket
retry count persisted in an upserted marker comment, and escalate to
`needs-human` once a bucket's cap is reached or the marker comment cannot
be trusted. This module is the pure, network-free wrapper the trusted
post-script invokes (wired in issue #1273), following
the precedent set by `scripts/coordinator_mutations.py` and
`scripts/coordinator_admission.py`: it never calls the GitHub API itself.

Four concerns, kept distinct:

* ``classify_run_outcome`` buckets the last ended run (REQ-COORD-00037),
  treating GitHub's failure-family conclusions (`failure`, `cancelled`,
  `timed_out`, `startup_failure`) as failed runs; `skipped`, `neutral`,
  `stale`, and `action_required` raise ``RedispatchError`` so callers fail
  closed on ambiguous signals instead of re-dispatching on them. It also
  fails closed to ``OUTCOME_REPORT_UNUSABLE`` when a no-PR success cannot
  be classified because the main evidence report is missing,
  incomplete, or records a collection error (REQ-COORD-00038).
* ``read_retry_marker`` parses the issue's upserted marker comment,
  trusting the recorded retry counts only when the comment's author is
  one of the coordinator's own trusted identities, and reports *why* a
  marker could not be trusted (absent, malformed, or untrusted author)
  so a caller can escalate per REQ-COORD-00046.
* ``decide_redispatch`` applies the bounded, guarded re-dispatch
  eligibility rules of REQ-COORD-00039 (failed/cancelled conclusion, cap
  3) and REQ-COORD-00040 (no-PR untested, cap 2).
* ``decide_escalation`` applies REQ-COORD-00041's cap-reached escalation
  and REQ-COORD-00046's unreadable-marker escalation.

``reset_retry_counts`` implements REQ-COORD-00043 and ``render_marker``
implements the write side of REQ-COORD-00042 (both initial marker
creation at admission and the in-place update after a classified run).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

try:
    from validate_coordinator_proposal import COORDINATION_LABELS
except ImportError:  # imported as ``scripts.<module>``
    from scripts.validate_coordinator_proposal import COORDINATION_LABELS

# Not part of `COORDINATION_LABELS` (scripts/validate_coordinator_proposal.py
# documents why that canonical set omits it: an issue carrying
# `needs-human` is not eligible for automatic re-dispatch at all, so no
# admission or proposal-planning code path needs it in that set). Re-dispatch
# and escalation both need to recognize and apply it, so it is named here
# with the same constant name `scripts/conflict_router.py` already uses for
# the same label string.
NEEDS_HUMAN_LABEL = "needs-human"

# REQ-COORD-00039/00040: an issue carrying any of these is not eligible for
# automatic re-dispatch. `ready-to-code` and `assignment-active` are not
# blocking -- an issue being re-evaluated after a dispatched run ordinarily
# still carries both.
BLOCKING_LABELS = frozenset({NEEDS_HUMAN_LABEL, "needs-replan", "queued", "superseded"})

PREFLIGHT_RETRY_CAP = 3
NO_PR_RETRY_CAP = 2
REDISPATCH_BACKOFF_MINUTES = 60

OUTCOME_FAILED_OR_CANCELLED = "failed_or_cancelled"
OUTCOME_SUCCESS_WITH_PR = "success_with_pr"
OUTCOME_SUCCESS_NO_PR_UNTESTED = "success_no_pr_untested"
OUTCOME_SUCCESS_NO_PR_TESTED = "success_no_pr_tested"
OUTCOME_REPORT_UNUSABLE = "report_unusable_no_action"

# GitHub's failure-family conclusions. `skipped`, `neutral`, `stale`, and
# `action_required` deliberately do NOT classify: they raise RedispatchError
# so callers fail closed on an ambiguous signal instead of re-dispatching.
_FAILED_CONCLUSIONS = frozenset(
    {"failure", "cancelled", "timed_out", "startup_failure"}
)

# Mirrors scripts/generate_evidence_report.py's per-requirement status
# values (PASSING / FAILING / SKIPPED / UNTESTED / INCOMPLETE); imported as
# string literals rather than the sibling module's constants to avoid a
# dependency this planning module otherwise has no reason to carry.
_UNTESTED_STATUS = "untested"
_FAILING_STATUS = "failing"

# The default set of GitHub logins the coordinator's own trusted automation
# posts marker comments as. `.fullsend/scripts/pre-protobot-coordinator.sh`
# documents the same three identities for the trusted post-script bot
# identity. A caller may narrow or replace this set (for example, a
# repository configuring a different bot login).
DEFAULT_TRUSTED_LOGINS = frozenset(
    {"fullsend-ai-retro[bot]", "fullsend-ai-coder[bot]", "fullsend-ai[bot]"}
)

RETRY_MARKER_PREFIX = "<!-- protobot-coordinator:retry-marker:"
RETRY_MARKER_SUFFIX = " -->"

MARKER_ABSENT = "absent"
MARKER_MALFORMED = "malformed"
MARKER_UNTRUSTED_AUTHOR = "untrusted_author"


class RedispatchError(RuntimeError):
    """Raised for malformed input this module cannot reason about."""


def _report_is_usable(evidence_report: dict[str, Any] | None) -> bool:
    """Return whether *evidence_report* is a complete, error-free report.

    Fails closed (REQ-COORD-00038): ``None`` (report not collected), a
    missing or non-``complete`` ``status``, a recorded ``error`` key, or
    a malformed ``requirements`` field (must be a list of dicts with
    hashable string IDs) all count as unusable, matching
    `scripts/coordinator_mutations.py`'s ``check_settled_status`` "fail
    closed on a missing or unreadable snapshot file" precedent.
    """
    if not isinstance(evidence_report, dict) or not evidence_report:
        return False
    if evidence_report.get("status") != "complete" or evidence_report.get("error"):
        return False
    requirements = evidence_report.get("requirements")
    if not isinstance(requirements, list):
        return False
    return all(
        isinstance(item, dict) and isinstance(item.get("requirement_id"), str)
        for item in requirements
    )


def classify_run_outcome(
    conclusion: str,
    has_linked_pull_request: bool,
    evidence_report: dict[str, Any] | None,
    scoped_requirement_ids: list[str],
) -> str:
    """Classify a dispatched coder run's ended outcome (REQ-COORD-00037).

    *conclusion* is the ended run's GitHub Actions-style conclusion
    (``"failure"``, ``"cancelled"``, ``"timed_out"``, ``"startup_failure"``,
    or ``"success"``; ``"skipped"``, ``"neutral"``, ``"stale"``, and
    ``"action_required"`` raise ``RedispatchError`` so callers fail closed
    rather than re-dispatch on an ambiguous signal).
    *has_linked_pull_request* is whether a pull request is linked to the
    issue by the dispatch. For a no-PR success, *evidence_report* and
    *scoped_requirement_ids* decide whether any still-active scoped
    requirement is untested in a complete main evidence report
    (REQ-COORD-00038 governs an unusable report).
    """
    if conclusion in _FAILED_CONCLUSIONS:
        return OUTCOME_FAILED_OR_CANCELLED
    if conclusion != "success":
        raise RedispatchError(f"unrecognized run conclusion: {conclusion!r}")
    if has_linked_pull_request:
        return OUTCOME_SUCCESS_WITH_PR
    if not _report_is_usable(evidence_report):
        return OUTCOME_REPORT_UNUSABLE
    if _untested_requirement_ids(evidence_report, scoped_requirement_ids):
        return OUTCOME_SUCCESS_NO_PR_UNTESTED
    return OUTCOME_SUCCESS_NO_PR_TESTED


def _untested_requirement_ids(
    evidence_report: dict[str, Any] | None, scoped_requirement_ids: list[str]
) -> list[str]:
    if not _report_is_usable(evidence_report):
        return []
    statuses_by_id = {
        requirement["requirement_id"]: requirement.get("status")
        for requirement in (evidence_report or {}).get("requirements", [])
    }
    return [
        req_id
        for req_id in scoped_requirement_ids
        if statuses_by_id.get(req_id) == _UNTESTED_STATUS
    ]


def _report_has_no_failures(evidence_report: dict[str, Any] | None) -> bool:
    return not any(
        requirement.get("status") == _FAILING_STATUS
        for requirement in (evidence_report or {}).get("requirements", [])
        if isinstance(requirement, dict)
    )


def render_marker(
    preflight_retry_count: int, no_pr_retry_count: int, last_run_id: str | None
) -> str:
    """Render the one machine-readable retry marker comment (REQ-COORD-00042).

    Used both to initialize a freshly admitted managed issue's marker
    (zero counts, the admitting run's identifier) and to re-render the
    same comment body for an in-place update after a classified run.
    """
    payload = {
        "preflight_retry_count": preflight_retry_count,
        "no_pr_retry_count": no_pr_retry_count,
        "last_run_id": last_run_id,
    }
    digest = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    lines = [
        RETRY_MARKER_PREFIX + digest + RETRY_MARKER_SUFFIX,
        "",
        "Coordinator retry marker (machine-readable; do not edit).",
        f"- Preflight retry count: {preflight_retry_count}",
        f"- No-PR retry count: {no_pr_retry_count}",
        f"- Last dispatched run: {last_run_id or 'none'}",
    ]
    return "\n".join(lines)


def read_retry_marker(
    comments: list[dict[str, Any]],
    trusted_logins: frozenset[str] = DEFAULT_TRUSTED_LOGINS,
) -> dict[str, Any]:
    """Read back the retry marker comment, trusting only *trusted_logins*.

    Returns ``{"ok": True, "preflight_retry_count": int, "no_pr_retry_count":
    int, "last_run_id": str | None}`` when a marker comment authored by a
    trusted login parses cleanly. Otherwise returns ``{"ok": False,
    "reason": "absent" | "malformed" | "untrusted_author"}``
    (REQ-COORD-00042, REQ-COORD-00046): no marker-prefixed comment at all is
    ``absent``; one from a trusted login that fails to parse is
    ``malformed``; one that parses but is not authored by a trusted login
    is ``untrusted_author`` even though a forged comment could otherwise
    look well-formed.
    """
    prefixed = [
        comment
        for comment in comments
        if isinstance(comment, dict)
        and RETRY_MARKER_PREFIX in (comment.get("body") or "")
    ]
    if not prefixed:
        return {"ok": False, "reason": MARKER_ABSENT}
    trusted = [
        comment
        for comment in prefixed
        if ((comment.get("user") or {}).get("login")) in trusted_logins
    ]
    if not trusted:
        return {"ok": False, "reason": MARKER_UNTRUSTED_AUTHOR}
    return _parse_marker_body(trusted[-1].get("body") or "")


def _parse_marker_body(body: str) -> dict[str, Any]:
    """Parse one trusted-author marker comment body, failing closed.

    Split out of `read_retry_marker` to keep each function's cyclomatic
    complexity low: this handles only the JSON-payload shape checks once
    the caller has already established the comment's prefix and author
    are trustworthy.
    """
    start = body.find(RETRY_MARKER_PREFIX) + len(RETRY_MARKER_PREFIX)
    end = body.find(RETRY_MARKER_SUFFIX, start)
    if end == -1:
        return {"ok": False, "reason": MARKER_MALFORMED}
    try:
        payload = json.loads(body[start:end])
    except json.JSONDecodeError:
        return {"ok": False, "reason": MARKER_MALFORMED}
    if not isinstance(payload, dict):
        return {"ok": False, "reason": MARKER_MALFORMED}
    required = ("preflight_retry_count", "no_pr_retry_count", "last_run_id")
    if any(key not in payload for key in required):
        return {"ok": False, "reason": MARKER_MALFORMED}
    preflight, no_pr = payload["preflight_retry_count"], payload["no_pr_retry_count"]
    for count in (preflight, no_pr):
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return {"ok": False, "reason": MARKER_MALFORMED}
    return {
        "ok": True,
        "preflight_retry_count": preflight,
        "no_pr_retry_count": no_pr,
        "last_run_id": payload["last_run_id"],
    }


def reset_retry_counts(last_run_id: str | None) -> dict[str, Any]:
    """Return a zeroed marker payload for a reset trigger (REQ-COORD-00043).

    A human `/fs-code` comment, a human coordination/assignment label add
    or remove (excluding the coordinator's own label mutations), or a
    pull request the coordinator linked to the issue opening or closing
    each reset both retry counts to zero.
    """
    return {
        "preflight_retry_count": 0,
        "no_pr_retry_count": 0,
        "last_run_id": last_run_id,
    }


def decide_redispatch(
    outcome: str,
    labels: list[str],
    marker: dict[str, Any],
    evidence_report: dict[str, Any] | None,
    run_is_live: bool,
    open_pull_request_linked: bool,
    dependencies_satisfied: bool,
    minutes_since_previous_dispatch: float | None,
    scoped_requirement_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Decide bounded automatic re-dispatch eligibility.

    Implements REQ-COORD-00039 (``OUTCOME_FAILED_OR_CANCELLED``, cap
    `PREFLIGHT_RETRY_CAP`, bucket ``"preflight"``) and REQ-COORD-00040
    (``OUTCOME_SUCCESS_NO_PR_UNTESTED``, cap `NO_PR_RETRY_CAP`, bucket
    ``"no_pr"``, which additionally requires a comment naming each
    untested still-active scoped requirement ID and the `@req:`-tagged
    Gherkin evidence convention). Returns ``{"eligible": bool, "reason":
    str, "bucket": "preflight" | "no_pr" | None, "retry_count": int | None,
    "untested_requirement_ids": list[str], "comment": str | None}``. A
    caller only increments the returned bucket's count on an eligible
    decision -- this function reports eligibility, it does not mutate the
    marker.
    """
    untested_ids = (
        []
        if outcome != OUTCOME_SUCCESS_NO_PR_UNTESTED
        else _untested_requirement_ids(evidence_report, scoped_requirement_ids or [])
    )

    def _decision(
        eligible: bool, reason: str, bucket: str | None, count: int | None
    ) -> dict[str, Any]:
        comment = None
        if eligible and bucket == "no_pr":
            req_list = ", ".join(sorted(untested_ids))
            comment = (
                "Re-dispatching: the latest main evidence report still shows "
                f"requirement(s) {req_list} untested. Demonstrate each with a "
                "Gherkin feature file carrying its `@req:<ID>` tag."
            )
        return {
            "eligible": eligible,
            "reason": reason,
            "bucket": bucket,
            "retry_count": count,
            "untested_requirement_ids": untested_ids,
            "comment": comment,
        }

    if outcome == OUTCOME_FAILED_OR_CANCELLED:
        bucket, cap, count = (
            "preflight",
            PREFLIGHT_RETRY_CAP,
            marker.get("preflight_retry_count", 0),
        )
    elif outcome == OUTCOME_SUCCESS_NO_PR_UNTESTED:
        bucket, cap, count = (
            "no_pr",
            NO_PR_RETRY_CAP,
            marker.get("no_pr_retry_count", 0),
        )
    else:
        return _decision(False, f"outcome {outcome!r} does not re-dispatch", None, None)

    if not marker.get("ok", False):
        return _decision(False, "retry marker is unreadable", bucket, None)

    blocking = BLOCKING_LABELS.intersection(labels)
    elapsed_ok = minutes_since_previous_dispatch is not None and (
        minutes_since_previous_dispatch >= REDISPATCH_BACKOFF_MINUTES
    )
    guards = (
        (bool(blocking), f"blocked by label(s) {sorted(blocking)}"),
        (
            not _report_is_usable(evidence_report)
            or not _report_has_no_failures(evidence_report),
            "latest main evidence report is not complete and failure-free",
        ),
        (run_is_live, "a run is live for this issue"),
        (open_pull_request_linked, "an open pull request is linked to this issue"),
        (not dependencies_satisfied, "dependencies are not satisfied"),
        (count >= cap, f"{bucket} retry count {count} has reached its cap {cap}"),
        (
            not elapsed_ok,
            (
                f"fewer than {REDISPATCH_BACKOFF_MINUTES} minutes have elapsed "
                "since the previous dispatch"
            ),
        ),
    )
    for blocked, reason in guards:
        if blocked:
            return _decision(False, reason, bucket, count)
    return _decision(True, "eligible for bounded automatic re-dispatch", bucket, count)


def _resolve_untested_ids(
    untested_requirement_ids: list[str] | None,
    evidence_report: dict[str, Any] | None,
    scoped_requirement_ids: list[str] | None,
) -> list[str]:
    if untested_requirement_ids is not None:
        return list(untested_requirement_ids)
    if evidence_report is not None and scoped_requirement_ids:
        return _untested_requirement_ids(evidence_report, scoped_requirement_ids)
    return []


def _escalation_bucket(
    outcome: str, marker: dict[str, Any]
) -> tuple[int, int, str] | None:
    if outcome == OUTCOME_FAILED_OR_CANCELLED:
        return (
            marker.get("preflight_retry_count", 0),
            PREFLIGHT_RETRY_CAP,
            "failed or cancelled run",
        )
    if outcome == OUTCOME_SUCCESS_NO_PR_UNTESTED:
        return (
            marker.get("no_pr_retry_count", 0),
            NO_PR_RETRY_CAP,
            "no-PR success with untested scope",
        )
    return None


def decide_escalation(
    outcome: str,
    labels: list[str],
    marker: dict[str, Any],
    evidence_report: dict[str, Any] | None = None,
    scoped_requirement_ids: list[str] | None = None,
    untested_requirement_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Decide whether to escalate to `needs-human` (REQ-COORD-00041, 00046).

    Two independent triggers: the applicable retry count has already
    reached its cap for a failed/cancelled or no-PR-untested outcome
    (REQ-COORD-00041), or the retry marker itself is unreadable --
    absent, malformed, or not authored by a trusted identity
    (REQ-COORD-00046). Escalation is suppressed if the issue already
    carries `needs-human`, or if the run's outcome is an unusable
    evidence report (REQ-COORD-00038). Cap-reached escalation is
    additionally suppressed if the issue carries `needs-replan`, `queued`,
    or `superseded` (those labels mean a human or an earlier triage decision
    already owns the issue's next step); an unreadable marker escalates
    regardless of those labels per REQ-COORD-00046. When cap-reached
    escalation occurs, the comment summarizes the retry count cap and
    any remaining untested scoped requirement IDs.

    Returns ``{"escalate": bool, "reason": str, "remove_label": str | None,
    "apply_label": "needs-human" | None, "comment": str | None}``.
    """
    if NEEDS_HUMAN_LABEL in labels:
        blocking = BLOCKING_LABELS.intersection(labels)
        return {
            "escalate": False,
            "reason": f"blocked by label(s) {sorted(blocking)}",
            "remove_label": None,
            "apply_label": None,
            "comment": None,
        }

    if outcome == OUTCOME_REPORT_UNUSABLE:
        return {
            "escalate": False,
            "reason": f"outcome {outcome!r} does not escalate",
            "remove_label": None,
            "apply_label": None,
            "comment": None,
        }

    prior_coordination_label = next(
        (label for label in labels if label in COORDINATION_LABELS), None
    )

    if not marker.get("ok", False):
        comment = (
            "This issue's retry marker is unreadable "
            f"({marker.get('reason', 'unknown')}); automatic re-dispatch is "
            "halted pending human review."
        )
        return {
            "escalate": True,
            "reason": "retry marker is unreadable",
            "remove_label": prior_coordination_label,
            "apply_label": NEEDS_HUMAN_LABEL,
            "comment": comment,
        }

    blocking = BLOCKING_LABELS.intersection(labels)
    if blocking:
        return {
            "escalate": False,
            "reason": f"blocked by label(s) {sorted(blocking)}",
            "remove_label": None,
            "apply_label": None,
            "comment": None,
        }

    bucket_info = _escalation_bucket(outcome, marker)
    if bucket_info is None:
        return {
            "escalate": False,
            "reason": f"outcome {outcome!r} does not escalate",
            "remove_label": None,
            "apply_label": None,
            "comment": None,
        }
    count, cap, bucket_desc = bucket_info

    if count < cap:
        return {
            "escalate": False,
            "reason": f"retry count {count} has not reached its cap {cap}",
            "remove_label": None,
            "apply_label": None,
            "comment": None,
        }

    untested_ids = _resolve_untested_ids(
        untested_requirement_ids, evidence_report, scoped_requirement_ids
    )
    req_suffix = (
        f" Remaining untested requirement(s): {', '.join(sorted(untested_ids))}."
        if untested_ids
        else ""
    )
    comment = (
        f"Automatic re-dispatch is halted: the {bucket_desc} retry count "
        f"({count}) has reached its cap ({cap}).{req_suffix}"
    )
    return {
        "escalate": True,
        "reason": f"{bucket_desc} retry count {count} reached its cap {cap}",
        "remove_label": prior_coordination_label,
        "apply_label": NEEDS_HUMAN_LABEL,
        "comment": comment,
    }


def _cmd_classify(args: argparse.Namespace) -> int:
    evidence_report, error = _load_json_or_error(
        args.evidence_report_file, "evidence report"
    )
    if error:
        sys.stderr.write(f"{error}\n")
        return 1
    scoped_ids = args.scoped_requirement_id or []
    try:
        outcome = classify_run_outcome(
            args.conclusion, args.linked_pull_request, evidence_report, scoped_ids
        )
    except RedispatchError as exc:
        sys.stderr.write(f"classification error: {exc}\n")
        return 1
    print(json.dumps({"outcome": outcome}, indent=2))
    return 0


def _cmd_read_marker(args: argparse.Namespace) -> int:
    comments_data, error = _load_json_or_error(args.comments_file, "comments")
    if error:
        sys.stderr.write(f"{error}\n")
        return 1
    comments = comments_data if isinstance(comments_data, list) else []
    trusted = (
        frozenset(args.trusted_login) if args.trusted_login else DEFAULT_TRUSTED_LOGINS
    )
    print(json.dumps(read_retry_marker(comments, trusted), indent=2))
    return 0


def _cmd_render_marker(args: argparse.Namespace) -> int:
    print(
        render_marker(
            args.preflight_retry_count, args.no_pr_retry_count, args.last_run_id
        )
    )
    return 0


def _cmd_reset_marker(args: argparse.Namespace) -> int:
    print(json.dumps(reset_retry_counts(args.last_run_id), indent=2))
    return 0


def _extract_evaluate_guards(payload: dict[str, Any]) -> tuple[bool, bool, bool]:
    run_is_live = (
        True if payload.get("run_is_live") is None else bool(payload["run_is_live"])
    )
    open_pull_request_linked = (
        True
        if payload.get("open_pull_request_linked") is None
        else bool(payload["open_pull_request_linked"])
    )
    dependencies_satisfied = (
        False
        if payload.get("dependencies_satisfied") is None
        else bool(payload["dependencies_satisfied"])
    )
    return run_is_live, open_pull_request_linked, dependencies_satisfied


def _cmd_evaluate(args: argparse.Namespace) -> int:
    payload, error = _load_json_or_error(args.input, "input")
    if error:
        sys.stderr.write(f"{error}\n")
        return 1
    if not isinstance(payload, dict):
        sys.stderr.write(
            f"expected JSON object in {args.input}, got {type(payload).__name__}\n"
        )
        return 1
    conclusion = payload.get("conclusion")
    if not isinstance(conclusion, str) or not conclusion:
        sys.stderr.write(
            f"missing or invalid 'conclusion' in evaluate input: {args.input}\n"
        )
        return 1
    evidence_report = payload.get("evidence_report")
    scoped_ids = payload.get("scoped_requirement_ids") or []
    try:
        outcome = classify_run_outcome(
            conclusion,
            bool(payload.get("linked_pull_request")),
            evidence_report,
            scoped_ids,
        )
    except RedispatchError as exc:
        sys.stderr.write(f"classification error: {exc}\n")
        return 1
    trusted = frozenset(payload.get("trusted_logins") or DEFAULT_TRUSTED_LOGINS)
    marker = read_retry_marker(payload.get("marker_comments") or [], trusted)
    labels = payload.get("labels") or []
    run_is_live, open_pr_linked, deps_satisfied = _extract_evaluate_guards(payload)
    redispatch = decide_redispatch(
        outcome,
        labels,
        marker,
        evidence_report,
        run_is_live,
        open_pr_linked,
        deps_satisfied,
        payload.get("minutes_since_previous_dispatch"),
        scoped_requirement_ids=scoped_ids,
    )
    escalation = decide_escalation(
        outcome,
        labels,
        marker,
        evidence_report=evidence_report,
        scoped_requirement_ids=scoped_ids,
    )
    result = {
        "outcome": outcome,
        "marker": marker,
        "redispatch": redispatch,
        "escalation": escalation,
    }
    print(json.dumps(result, indent=2))
    return 0


def _load_json_or_error(
    path: Path | None, description: str
) -> tuple[Any | None, str | None]:
    if path is None:
        return None, None
    try:
        text = path.read_text(encoding="utf-8").strip()
        if not text:
            return None, None
        return json.loads(text), None
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"could not parse {description} JSON from {path}: {exc}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    classify_parser = subparsers.add_parser(
        "classify", help="classify a dispatched coder run's ended outcome"
    )
    classify_parser.add_argument("--conclusion", required=True)
    classify_parser.add_argument("--linked-pull-request", action="store_true")
    classify_parser.add_argument("--evidence-report-file", type=Path, default=None)
    classify_parser.add_argument("--scoped-requirement-id", action="append", default=[])
    classify_parser.set_defaults(func=_cmd_classify)

    read_marker_parser = subparsers.add_parser(
        "read-marker", help="read back the retry marker comment, failing closed"
    )
    read_marker_parser.add_argument("--comments-file", type=Path, required=True)
    read_marker_parser.add_argument("--trusted-login", action="append", default=[])
    read_marker_parser.set_defaults(func=_cmd_read_marker)

    render_marker_parser = subparsers.add_parser(
        "render-marker", help="render the retry marker comment body"
    )
    render_marker_parser.add_argument(
        "--preflight-retry-count", type=int, required=True
    )
    render_marker_parser.add_argument("--no-pr-retry-count", type=int, required=True)
    render_marker_parser.add_argument("--last-run-id", default=None)
    render_marker_parser.set_defaults(func=_cmd_render_marker)

    reset_marker_parser = subparsers.add_parser(
        "reset-marker", help="render a zeroed marker payload for a reset trigger"
    )
    reset_marker_parser.add_argument("--last-run-id", default=None)
    reset_marker_parser.set_defaults(func=_cmd_reset_marker)

    evaluate_parser = subparsers.add_parser(
        "evaluate",
        help="classify a run, read its marker, and decide re-dispatch/escalation",
    )
    evaluate_parser.add_argument("--input", type=Path, required=True)
    evaluate_parser.set_defaults(func=_cmd_evaluate)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
