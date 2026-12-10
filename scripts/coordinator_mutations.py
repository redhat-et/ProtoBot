#!/usr/bin/env python3
"""Deterministic mutation planning for the trusted coordinator post-script.

`.fullsend/scripts/post-protobot-coordinator.sh` (issue #369) validates a
coordinator agent proposal (`scripts/validate_coordinator_proposal.py`) and
then must apply only the mutations the proposal actually authorizes,
restricted to allowed issue mutations and status comments
(docs/architecture.md, "Trusted state and credential boundary": "the new
trusted post-script restricts its use to allowed issue mutations and
status, not PR writes").

This module is the deterministic wrapper docs/architecture.md describes in
"Planning, issue scope, and queue reconciliation": it "validates
requirement references, scope overlap, current evidence, queued-only
rewrites, and dispatch preconditions; it does not claim semantic
grouping". It never calls the GitHub API itself -- it is pure,
network-free logic over the already-validated proposal and the
credential-free snapshot `.fullsend/scripts/pre-protobot-coordinator.sh`
staged (`.fullsend-coordinator-snapshot/`) -- so it is unit-testable
without a live repository, following the precedent set by
`scripts/verify_harness_digest.py` and `scripts/verify_evidence_artifact.py`.

Two kinds of problems are kept distinct:

* ``check_preconditions`` returns *hard* errors. Any one of them means the
  whole proposal is untrustworthy with respect to the current repository
  state (it targets the excluded status issue, claims a requirement two
  managed issues already hold, or rewrites an issue that is not eligible
  for a queued-only rewrite). The caller must apply zero mutations when
  this list is non-empty, the same "fail closed" rule schema validation
  follows.
* ``build_plan`` assumes preconditions already passed and returns the
  ordered mutation operations to apply, plus any *closure candidates* that
  still need a live main-HEAD recheck and a live settled-state check
  immediately before the post-script closes them (docs/architecture.md,
  "Completion and closure": "Recheck HEAD before each issue closure, not
  just once per batch"). A closure candidate that this module's own
  (staged, possibly stale) view of live runs and open pull requests
  already shows as unsettled is reported as *deferred* instead, and the
  caller performs no live recheck for it at all.

Scope decision -- recorded here rather than in docs/architecture.md because
it is implementation detail, not specification (the same convention
`.fullsend/README.md` "Coordinator preflight" uses): the coordinator agent
definition (`.fullsend/agents/protobot-coordinator.md`, "Non-goals") is
planning-only and never proposes closing a managed issue for *completion*
-- only `supersede` carries an implied closure, once its replacement issues
exist. This module therefore implements the closure *mechanics* (HEAD
recheck, settled check, evaluated-SHA/evidence/reviewer-link comment)
completely and applies them to the one case the current proposal schema
supports end to end for a coordinator-agent proposal: `supersede`.

Full evidence-driven completion closure (docs/architecture.md, "Completion
and closure": "A managed issue closes only when every still-active scoped
requirement has adequate tests"; REQ-COORD-00022, REQ-COORD-00023) evaluates
the scope of `assignment-active` issues. The proposal schema `requirements`
fields carry only new scope for a queued/new issue, never the evaluated scope
of an assignment-active issue; no proposal action is a completion closure and
`update`/`split`/`combine`/`supersede` reject assignment-active targets --
that, not missing scope, is why the proposal path never closes for
completion. `scripts/coordinator_admission.py` (issue #370) already parses
issue body scope (`scripts/parse_managed_issue_scope.py`) independently of
any proposal, so it -- not this module -- implements completion closure, for
`assignment-active` issues, reusing this module's `check_settled_status`
and the post-script's shared closure-comment mechanics with its own
`reason: "completion"` closure candidates. See that module's docstring,
"Evidence-driven completion closure", for the scope decision. A `queued`
issue only becomes a completion candidate once admission's ordinary
dispatch makes it `assignment-active`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

try:
    from parse_managed_issue_scope import SCOPE_STATUS_OK, parse_scope
except ImportError:  # imported as ``scripts.<module>``
    from scripts.parse_managed_issue_scope import SCOPE_STATUS_OK, parse_scope

# A pull request or workflow run is linked to issue N when its branch
# follows the `agent/<N>-...` or `issue/<N>-...` convention already used
# across this repository's own history (see e.g. branches
# `agent/367-coordinator-preflight-script` and
# `issue/364-coordinator-status-issue`). The staged snapshot carries no
# more direct issue<->PR/run linkage field, so this heuristic is the only
# settled-state signal available without a live API call.
_LINKED_BRANCH_PATTERN = re.compile(r"^(?:agent|issue)/(\d+)-")
_DEPENDENCIES_LINE_RE = re.compile(r"^Dependencies:[ \t]*(.*)$", re.MULTILINE)

COORDINATION_LABELS = frozenset(
    {"queued", "ready-to-code", "needs-replan", "superseded"}
)
ASSIGNMENT_ACTIVE_LABEL = "assignment-active"

STATUS_DIGEST_MARKER_PREFIX = "<!-- protobot-coordinator:state-digest:"


class PlanError(RuntimeError):
    """Raised when a plan cannot be built because preconditions failed."""


def load_snapshot(snapshot_dir: Path) -> dict[str, Any]:
    """Load the staged snapshot files the pre-script wrote into *snapshot_dir*."""

    def _read_json(name: str, default: Any) -> Any:
        path = snapshot_dir / name
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            if name in ("open-pull-requests.json", "live-runs.json"):
                return default
            raise

    digest_path = snapshot_dir / "state-digest.txt"
    digest = (
        digest_path.read_text(encoding="utf-8").strip() if digest_path.exists() else ""
    )

    return {
        "snapshot": _read_json("snapshot.json", {}),
        "open_issues": _read_json("open-issues.json", []),
        "open_pull_requests": _read_json("open-pull-requests.json", None),
        "live_runs": _read_json("live-runs.json", None),
        "evidence_report": _read_json("evidence-report.json", {}),
        "review_comments": _read_json("review-comments.json", []),
        "state_digest": digest,
    }


def _issue_by_number(
    open_issues: list[dict[str, Any]], number: int
) -> dict[str, Any] | None:
    for issue in open_issues:
        if issue.get("number") == number:
            return issue
    return None


def _branch_linked_issue(branch: str | None) -> int | None:
    if not branch:
        return None
    match = _LINKED_BRANCH_PATTERN.match(branch)
    if not match:
        return None
    return int(match.group(1))


def check_settled_status(
    issues: set[int],
    open_pull_requests: list[dict[str, Any]] | None,
    live_runs: list[dict[str, Any]] | None,
) -> str | None:
    """Return a diagnostic string if any issue in *issues* is unsettled, or None.

    Fails closed: if either *open_pull_requests* or *live_runs* is None
    (indicating the backing snapshot file was missing or could not be read),
    settled status cannot be confirmed and a diagnostic is returned.
    """
    if open_pull_requests is None or live_runs is None:
        missing: list[str] = []
        if open_pull_requests is None:
            missing.append("open_pull_requests")
        if live_runs is None:
            missing.append("live_runs")
        return f"unsettled: snapshot is missing or unreadable for {', '.join(missing)}"
    for pull_request in open_pull_requests:
        head = pull_request.get("head")
        branch = head.get("ref") if isinstance(head, dict) else head
        linked = _branch_linked_issue(branch)
        if linked in issues:
            return f"unsettled: open pull request linked to #{linked} (head: {branch})"
    for run in live_runs:
        branch = run.get("head_branch")
        linked = _branch_linked_issue(branch)
        if linked in issues:
            return (
                f"unsettled: live workflow run linked to #{linked} "
                f"(head_branch: {branch})"
            )
    return None


def _is_settled(
    number: int,
    open_pull_requests: list[dict[str, Any]] | None,
    live_runs: list[dict[str, Any]] | None,
) -> bool:
    """Return whether no open pull request or live run is linked to *number*."""
    return check_settled_status({number}, open_pull_requests, live_runs) is None


def _requirement_ids_in_proposal(proposal: dict[str, Any]) -> dict[str, list[str]]:
    """Map each proposed requirement ID to the proposal location(s) claiming it."""
    claims: dict[str, list[str]] = {}
    for index, entry in enumerate(proposal.get("managed_issue_proposals", [])):
        where = f"managed_issue_proposals[{index}] ({entry.get('action')})"
        if entry.get("action") in ("create", "update"):
            reqs = list(dict.fromkeys(entry.get("requirements") or []))
            for req in reqs:
                claims.setdefault(req, []).append(where)
        elif entry.get("action") in ("split", "combine"):
            for r_idx, resulting in enumerate(entry.get("resulting_issues", [])):
                res_where = f"managed_issue_proposals[{index}].resulting_issues[{r_idx}] ({entry.get('action')})"
                reqs = list(dict.fromkeys(resulting.get("requirements") or []))
                for req in reqs:
                    claims.setdefault(req, []).append(res_where)
    return claims


def _active_requirement_statuses(
    evidence_report: dict[str, Any],
) -> dict[str, str] | None:
    """Return ``{requirement_id: status}`` from the staged evidence report, or None.

    `scripts/generate_evidence_report.py` lists every currently active
    requirement under ``requirements``, regardless of whether its status is
    ``passing`` or something else. A report whose status is not ``complete``
    or with an absent or malformed list means the pre-script could not stage
    a usable report; per REQ-COORD-00005, absent or incomplete evidence is
    unknown, not an all-clear, so callers must skip the checks this backs rather
    than treat an incomplete report as authoritative. A complete report with an
    explicitly empty ``requirements`` list authoritatively reports zero active
    requirements.
    """
    if not isinstance(evidence_report, dict):
        return None
    if evidence_report.get("status") != "complete":
        return None
    requirements = evidence_report.get("requirements")
    if not isinstance(requirements, list):
        return None
    statuses: dict[str, str] = {}
    for entry in requirements:
        if not isinstance(entry, dict):
            return None
        requirement_id = entry.get("requirement_id")
        if isinstance(requirement_id, str):
            statuses[requirement_id] = entry.get("status")
    return statuses


def _rewritten_issue_numbers(proposal: dict[str, Any]) -> set[int]:
    """Return existing issue numbers this proposal rewrites or retires.

    `update` replaces its own issue's scope; `split` retires its source
    issue in favor of its resulting issues; `combine` retires every source
    issue in favor of its resulting issues; `supersede` retires its target
    issue. These are excluded from the existing-claim scope-overlap check
    below because the proposal itself is the thing changing what they hold
    or retiring them.
    """
    numbers: set[int] = set()
    for entry in proposal.get("managed_issue_proposals", []):
        action = entry.get("action")
        if action in ("update", "split", "supersede") and isinstance(
            entry.get("issue"), int
        ):
            numbers.add(entry["issue"])
        elif action == "combine":
            for number in entry.get("source_issues", []) or []:
                if isinstance(number, int):
                    numbers.add(number)
    return numbers


def _existing_requirement_holders(
    open_issues: list[dict[str, Any]],
    status_issue_number: int,
    exclude_numbers: set[int],
) -> tuple[dict[str, int], list[str]]:
    """Map each requirement ID an existing open managed issue already holds.

    Parses each issue's body with `scripts/parse_managed_issue_scope.py`,
    the same `Requirements:` convention `scripts/coordinator_admission.py`
    already uses for its own overlap and cycle detection, so proposal-time
    scope overlap is checked against the same source of truth admission-time
    dispatch does. Issues in *exclude_numbers* (ones this proposal itself
    rewrites or retires) and the coordinator status issue are skipped. Only
    managed issues (carrying a coordination label `queued`, `ready-to-code`,
    `needs-replan`, `superseded`, or `assignment-active`) are checked;
    unmanaged open issues are skipped. An issue whose body does not parse
    to a usable `Requirements:` line (scope status other than `ok`) produces
    a hard precondition error so an issue with unparseable scope is never
    treated as holding no requirements.
    """
    holders: dict[str, int] = {}
    errors: list[str] = []
    for issue in open_issues:
        number = issue.get("number")
        if (
            number is None
            or number == status_issue_number
            or number in exclude_numbers
            or issue.get("pull_request")
        ):
            continue
        labels = set(issue.get("labels") or [])
        if not (labels & COORDINATION_LABELS or ASSIGNMENT_ACTIVE_LABEL in labels):
            continue
        scope = parse_scope(issue.get("body"))
        if scope["status"] != SCOPE_STATUS_OK:
            errors.append(f"#{number}: scope could not be verified ({scope['status']})")
            continue
        for requirement_id in scope["requirements"]:
            holders.setdefault(requirement_id, number)
    return holders, errors


def check_preconditions(
    proposal: dict[str, Any], snapshot: dict[str, Any], status_issue_number: int
) -> list[str]:
    """Return hard precondition errors; an empty list means the proposal may apply.

    Covers the deterministic wrapper's documented responsibilities over
    staged data (docs/architecture.md, "Planning, issue scope, and queue
    reconciliation": "validates requirement references, scope overlap,
    current evidence, queued-only rewrites, and dispatch preconditions"):
    status-issue exclusion; requirement references against the staged
    evidence report's active requirement list; scope overlap, both within
    this one proposal and against requirements an existing, untouched
    managed issue already holds; current-evidence gap-accounting
    completeness (every active requirement without passing evidence
    accounted for exactly once); and the queued-only rewrite precondition
    (exempting `relabel` to `needs-replan`). The requirement-reference and
    gap-accounting checks are skipped entirely when the staged evidence
    report has no active requirement data (REQ-COORD-00005: absent evidence
    is unknown, not an all-clear).
    """
    errors: list[str] = []
    open_issues = snapshot.get("open_issues", [])
    open_pull_requests = snapshot.get("open_pull_requests")
    live_runs = snapshot.get("live_runs")

    staged_snapshot = snapshot.get("snapshot") or {}
    staged_main_sha = staged_snapshot.get("main_sha")
    if not staged_main_sha:
        errors.append("evaluated_main_sha: staged snapshot is missing main_sha")
    elif proposal.get("evaluated_main_sha") != staged_main_sha:
        errors.append(
            "evaluated_main_sha: proposal evaluated "
            f"{proposal.get('evaluated_main_sha')!r}, but the staged snapshot was taken at "
            f"{staged_main_sha!r}"
        )

    staged_status_issue = staged_snapshot.get("status_issue_number")
    if staged_status_issue is None:
        errors.append("status_issue: staged snapshot is missing status_issue_number")
    elif staged_status_issue != status_issue_number:
        errors.append(
            "status_issue: caller-supplied status issue "
            f"#{status_issue_number} does not match the staged snapshot's "
            f"#{staged_status_issue}"
        )

    def _reject_status_issue(number: Any, where: str) -> None:
        if number == status_issue_number:
            errors.append(
                f"{where}: targets the excluded coordinator status issue "
                f"#{status_issue_number}"
            )

    for index, entry in enumerate(proposal.get("reviewer_routing", [])):
        if (
            entry.get("token") == "review-intent-gap"
            and entry.get("source_issue_action") == "link"
        ):
            linked = entry.get("linked_source_issue")
            _reject_status_issue(
                linked,
                f"reviewer_routing[{index}].linked_source_issue",
            )
            if linked is not None:
                issue = _issue_by_number(open_issues, linked)
                if issue is None:
                    errors.append(
                        f"reviewer_routing[{index}].linked_source_issue: "
                        f"#{linked} is not an existing open issue"
                    )
                elif issue.get("pull_request"):
                    errors.append(
                        f"reviewer_routing[{index}].linked_source_issue: "
                        f"#{linked} is a pull request, not a managed issue"
                    )
        if entry.get("token") == "review-bad-plan":
            managed = entry.get("managed_issue")
            _reject_status_issue(managed, f"reviewer_routing[{index}].managed_issue")
            if managed is not None:
                issue = _issue_by_number(open_issues, managed)
                if issue is None:
                    errors.append(
                        f"reviewer_routing[{index}].managed_issue: "
                        f"#{managed} is not an existing open issue"
                    )
                elif issue.get("pull_request"):
                    errors.append(
                        f"reviewer_routing[{index}].managed_issue: "
                        f"#{managed} is a pull request, not a managed issue"
                    )

    for index, entry in enumerate(proposal.get("managed_issue_proposals", [])):
        where = f"managed_issue_proposals[{index}] ({entry.get('action')})"
        if entry.get("action") in ("create", "update"):
            reqs = entry.get("requirements") or []
            seen_reqs: set[str] = set()
            for r in reqs:
                if r in seen_reqs:
                    errors.append(
                        f"{where}.requirements: duplicate requirement ID {r!r} within entry"
                    )
                seen_reqs.add(r)
        elif entry.get("action") in ("split", "combine"):
            for r_idx, resulting in enumerate(entry.get("resulting_issues", [])):
                res_where = (
                    f"managed_issue_proposals[{index}].resulting_issues[{r_idx}]"
                )
                reqs = resulting.get("requirements") or []
                seen_reqs = set()
                for r in reqs:
                    if r in seen_reqs:
                        errors.append(
                            f"{res_where}.requirements: duplicate requirement ID {r!r} within resulting issue"
                        )
                    seen_reqs.add(r)

    proposal_claims = _requirement_ids_in_proposal(proposal)
    for requirement_id, locations in proposal_claims.items():
        if len(locations) > 1:
            errors.append(
                f"{requirement_id}: claimed by more than one proposal entry: {locations}"
            )

    # Scope overlap against existing, untouched managed issues: a proposal
    # must not claim a requirement ID an existing managed issue this
    # proposal does not rewrite or retire already holds.
    if proposal_claims:
        existing_holders, unverified_errors = _existing_requirement_holders(
            open_issues, status_issue_number, _rewritten_issue_numbers(proposal)
        )
        errors.extend(unverified_errors)
        for requirement_id, locations in proposal_claims.items():
            holder = existing_holders.get(requirement_id)
            if holder is not None:
                errors.append(
                    f"{locations[0]}: {requirement_id} is already held by existing "
                    f"managed issue #{holder}"
                )

    proposal_update_holders: dict[str, int] = {}
    proposal_update_entries: dict[int, dict[str, Any]] = {}
    for entry in proposal.get("managed_issue_proposals", []):
        if entry.get("action") == "update" and isinstance(entry.get("issue"), int):
            proposal_update_entries[entry["issue"]] = entry
            for req in entry.get("requirements") or []:
                if isinstance(req, str):
                    proposal_update_holders[req] = entry["issue"]

    for index, entry in enumerate(proposal.get("gap_accounting", [])):
        disposition = entry.get("disposition")
        requirement_id = entry.get("requirement_id")
        managed = entry.get("managed_issue")
        blocking = entry.get("blocking_issue")
        if managed is not None:
            _reject_status_issue(managed, f"gap_accounting[{index}].managed_issue")
            issue = _issue_by_number(open_issues, managed)
            if issue is None:
                errors.append(
                    f"gap_accounting[{index}].managed_issue: #{managed} is not an existing open issue"
                )
            elif issue.get("pull_request"):
                errors.append(
                    f"gap_accounting[{index}].managed_issue: #{managed} is a pull request, not a managed issue"
                )
            else:
                labels = set(issue.get("labels") or [])
                if "superseded" in labels:
                    errors.append(
                        f"gap_accounting[{index}].managed_issue: #{managed} carries "
                        "'superseded'; a superseded issue must not serve as "
                        "the recorded home of a requirement"
                    )
                elif not (
                    labels & COORDINATION_LABELS or ASSIGNMENT_ACTIVE_LABEL in labels
                ):
                    errors.append(
                        f"gap_accounting[{index}].managed_issue: #{managed} is not a managed issue"
                    )
                elif disposition == "queued":
                    if "queued" not in labels:
                        errors.append(
                            f"gap_accounting[{index}].managed_issue: #{managed} does not "
                            "carry the 'queued' label for disposition 'queued'"
                        )
                    elif "needs-replan" in labels:
                        errors.append(
                            f"gap_accounting[{index}].managed_issue: #{managed} carries "
                            "'needs-replan'; a needs-replan issue must not serve as "
                            "the recorded home of a requirement"
                        )
                elif disposition == "active" and "assignment-active" not in labels:
                    errors.append(
                        f"gap_accounting[{index}].managed_issue: #{managed} does not "
                        "carry the 'assignment-active' label for disposition 'active'"
                    )
                elif disposition == "dependency-blocked" and "queued" not in labels:
                    errors.append(
                        f"gap_accounting[{index}].managed_issue: #{managed} does not "
                        "carry the 'queued' label for disposition 'dependency-blocked'"
                    )

                if isinstance(requirement_id, str):
                    proposal_holder = proposal_update_holders.get(requirement_id)
                    if proposal_holder is not None and proposal_holder != managed:
                        errors.append(
                            f"gap_accounting[{index}].managed_issue: #{managed} does not "
                            f"match proposal update #{proposal_holder} claiming {requirement_id}"
                        )
                    elif proposal_holder is None and requirement_id in proposal_claims:
                        errors.append(
                            f"gap_accounting[{index}].managed_issue: #{managed} contradicts "
                            f"proposal claiming {requirement_id} in a new issue"
                        )
                    elif proposal_holder is None:
                        scope = parse_scope(issue.get("body"))
                        if scope.get("status") != SCOPE_STATUS_OK:
                            errors.append(
                                f"gap_accounting[{index}].managed_issue: #{managed} scope could "
                                f"not be verified ({scope.get('status')})"
                            )
                        else:
                            held_reqs = set(scope.get("requirements") or [])
                            if requirement_id not in held_reqs:
                                errors.append(
                                    f"gap_accounting[{index}].managed_issue: #{managed} does not "
                                    f"hold requirement {requirement_id}"
                                )

        if blocking is not None:
            _reject_status_issue(blocking, f"gap_accounting[{index}].blocking_issue")
            b_issue = _issue_by_number(open_issues, blocking)
            if b_issue is None:
                errors.append(
                    f"gap_accounting[{index}].blocking_issue: #{blocking} is not an existing open issue"
                )
            elif b_issue.get("pull_request"):
                errors.append(
                    f"gap_accounting[{index}].blocking_issue: #{blocking} is a pull request, not a managed issue"
                )
            else:
                b_labels = set(b_issue.get("labels") or [])
                if not (
                    b_labels & COORDINATION_LABELS
                    or ASSIGNMENT_ACTIVE_LABEL in b_labels
                ):
                    errors.append(
                        f"gap_accounting[{index}].blocking_issue: #{blocking} is not a managed issue"
                    )

        if disposition == "dependency-blocked" and managed is not None:
            m_issue = _issue_by_number(open_issues, managed)
            if m_issue is not None and not m_issue.get("pull_request"):
                if managed in proposal_update_entries:
                    update_entry = proposal_update_entries[managed]
                    update_deps = update_entry.get("dependencies") or []
                    if blocking is not None and blocking not in update_deps:
                        errors.append(
                            f"gap_accounting[{index}].blocking_issue: #{blocking} does not "
                            f"appear in proposal update #{managed} dependencies"
                        )
                else:
                    m_body = m_issue.get("body")
                    match = _DEPENDENCIES_LINE_RE.search(m_body or "")
                    if match is None:
                        errors.append(
                            f"gap_accounting[{index}].managed_issue: #{managed} is missing a Dependencies: line"
                        )
                    else:
                        dep_line = match.group(1).strip()
                        if dep_line.lower() == "none":
                            errors.append(
                                f"gap_accounting[{index}].blocking_issue: #{blocking} does not "
                                f"appear in #{managed} Dependencies: list"
                            )
                        else:
                            items = [item.strip() for item in dep_line.split(",")]
                            if not items or any(
                                not re.fullmatch(r"#\d+", item) for item in items
                            ):
                                errors.append(
                                    f"gap_accounting[{index}].managed_issue: #{managed} has an "
                                    f"unparseable Dependencies: line ({dep_line!r})"
                                )
                            else:
                                parsed_deps = [int(item[1:]) for item in items]
                                if blocking is not None and blocking not in parsed_deps:
                                    errors.append(
                                        f"gap_accounting[{index}].blocking_issue: #{blocking} does not "
                                        f"appear in #{managed} Dependencies: list"
                                    )

    # Requirement references and current-evidence gap accounting, both
    # gated on the staged evidence report carrying active requirement data
    # (None means unknown, per REQ-COORD-00005 -- skip rather than reject).
    requirement_statuses = _active_requirement_statuses(
        snapshot.get("evidence_report", {})
    )
    if requirement_statuses is not None:
        for requirement_id, locations in proposal_claims.items():
            if requirement_id not in requirement_statuses:
                errors.append(
                    f"{locations[0]}: {requirement_id} is not an active requirement "
                    "in the staged evidence report"
                )

        gap_entries_by_requirement: dict[str, int] = {}
        for index, entry in enumerate(proposal.get("gap_accounting", [])):
            requirement_id = entry.get("requirement_id")
            if not isinstance(requirement_id, str):
                continue
            gap_entries_by_requirement[requirement_id] = (
                gap_entries_by_requirement.get(requirement_id, 0) + 1
            )
            if requirement_id not in requirement_statuses:
                errors.append(
                    f"gap_accounting[{index}].requirement_id: {requirement_id} is not "
                    "an active requirement in the staged evidence report"
                )
        for requirement_id, count in gap_entries_by_requirement.items():
            if count > 1:
                errors.append(
                    f"gap_accounting: {requirement_id} is accounted for more than once"
                )
        for requirement_id, status in requirement_statuses.items():
            if (
                status != "passing"
                and gap_entries_by_requirement.get(requirement_id, 0) == 0
            ):
                errors.append(
                    f"gap_accounting: active requirement {requirement_id} without "
                    "passing evidence is not accounted for"
                )

    for index, entry in enumerate(proposal.get("managed_issue_proposals", [])):
        action = entry.get("action")
        where = f"managed_issue_proposals[{index}]"

        target_numbers: list[int] = []
        if action in ("update", "relabel", "split", "supersede"):
            target_numbers = [entry["issue"]]
        elif action == "combine":
            target_numbers = list(entry.get("source_issues", []))

        for number in target_numbers:
            _reject_status_issue(number, f"{where}.issue")

        if action == "supersede":
            for replacement in entry.get("replacement_issues", []):
                _reject_status_issue(replacement, f"{where}.replacement_issues")
                rep = _issue_by_number(open_issues, replacement)
                if rep is not None and rep.get("pull_request"):
                    errors.append(
                        f"{where}.replacement_issues: #{replacement} is a pull request, not a managed issue"
                    )

        # Every existing-issue target must actually exist in the staged
        # snapshot and must be a managed issue, not a pull request.
        if action in ("update", "relabel", "split", "combine", "supersede"):
            for number in target_numbers:
                issue = _issue_by_number(open_issues, number)
                if issue is None:
                    errors.append(
                        f"{where}.issue: #{number} is not an existing open issue"
                    )
                elif issue.get("pull_request"):
                    errors.append(
                        f"{where}.issue: #{number} is a pull request, not a managed issue"
                    )

        # The queued-only *scope rewrite* precondition
        # (docs/architecture.md, "Planning, issue scope, and queue
        # reconciliation") applies only to update, split, and combine --
        # proposals that change a managed issue's requirement scope.
        # `create` has nothing to rewrite yet, `relabel`-to-`needs-replan`
        # is explicitly exempt, and `supersede` is a status change with a
        # conditional closure, not a scope rewrite. Preserve active
        # assignments: update, split, combine, and supersede all reject
        # targets carrying 'assignment-active'.
        if action in ("update", "split", "combine"):
            for number in target_numbers:
                issue = _issue_by_number(open_issues, number)
                if issue is None or issue.get("pull_request"):
                    continue
                labels = set(issue.get("labels") or [])
                if "queued" not in labels:
                    errors.append(
                        f"{where}.issue: #{number} does not carry the 'queued' coordination "
                        "label; only a queued issue may be rewritten"
                    )
                if "assignment-active" in labels:
                    errors.append(
                        f"{where}.issue: #{number} carries 'assignment-active'; its scope "
                        "must not be rewritten while an assignment is active"
                    )
                settled_err = check_settled_status(
                    {number}, open_pull_requests, live_runs
                )
                if settled_err is not None:
                    errors.append(
                        f"{where}.issue: #{number} is not eligible for a queued-only "
                        f"rewrite ({settled_err})"
                    )
        elif action == "supersede":
            for number in target_numbers:
                issue = _issue_by_number(open_issues, number)
                if issue is None or issue.get("pull_request"):
                    continue
                labels = set(issue.get("labels") or [])
                if "assignment-active" in labels:
                    errors.append(
                        f"{where}.issue: #{number} carries 'assignment-active'; an active "
                        "assignment cannot be superseded until settled"
                    )

    return errors


def _issue_body(entry: dict[str, Any]) -> str:
    lines = [f"Intent: {entry['intent']}"]
    requirements = entry.get("requirements") or []
    lines.append("Requirements: " + ", ".join(requirements))
    dependencies = entry.get("dependencies") or []
    lines.append(
        "Dependencies: "
        + (", ".join(f"#{number}" for number in dependencies) or "none")
    )
    evidence_links = entry.get("evidence_links") or []
    lines.append("Evidence links: " + (", ".join(evidence_links) or "none"))
    lines.append("")
    lines.append(f"Rationale: {entry['rationale']}")
    lines.append("")
    lines.append("_(protobot-coordinator proposal)_")
    return "\n".join(lines)


def reviewer_links_for_issue(
    issue_numbers: set[int],
    reviewer_routing: list[dict[str, Any]],
    review_comments: list[dict[str, Any]],
) -> list[str]:
    """Return reviewer adequacy comment URLs relevant to the given issues."""
    links: list[str] = []
    for entry in reviewer_routing:
        target = entry.get("linked_source_issue") or entry.get("managed_issue")
        if target in issue_numbers and entry.get("review_comment_url"):
            links.append(entry["review_comment_url"])
    for comment in review_comments:
        url = comment.get("html_url")
        body = comment.get("body") or ""
        if not url:
            continue
        for num in issue_numbers:
            if re.search(rf"(?:#|\bissue\s+){num}\b", body, re.IGNORECASE):
                links.append(url)
                break
    return list(dict.fromkeys(links))


def build_plan(
    proposal: dict[str, Any], snapshot: dict[str, Any], status_issue_number: int
) -> dict[str, Any]:
    """Build the mutation plan for an already-precondition-checked proposal.

    Raises `PlanError` if `check_preconditions` would report any error --
    callers should call `check_preconditions` first and treat any result as
    fail-closed; this is a defensive second check so `build_plan` is never
    used standalone against an unvalidated proposal.
    """
    errors = check_preconditions(proposal, snapshot, status_issue_number)
    if errors:
        raise PlanError("; ".join(errors))

    open_pull_requests = snapshot.get("open_pull_requests")
    live_runs = snapshot.get("live_runs")

    issue_mutations: list[dict[str, Any]] = []
    closure_candidates: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []

    for entry in proposal.get("managed_issue_proposals", []):
        action = entry["action"]
        if action == "create":
            issue_mutations.append(
                {
                    "op": "create_issue",
                    "title": entry["intent"],
                    "body": _issue_body(entry),
                    "labels": ["queued"],
                }
            )
        elif action == "update":
            issue_mutations.append(
                {
                    "op": "update_issue",
                    "issue": entry["issue"],
                    "body": _issue_body(entry),
                    "set_coordination_label": "queued",
                }
            )
        elif action == "relabel":
            issue_mutations.append(
                {
                    "op": "relabel_issue",
                    "issue": entry["issue"],
                    "set_coordination_label": "needs-replan",
                    "comment": f"Flagged `needs-replan`: {entry['rationale']}",
                }
            )
        elif action == "split":
            for resulting in entry["resulting_issues"]:
                issue_mutations.append(
                    {
                        "op": "create_issue",
                        "title": resulting["intent"],
                        "body": _issue_body(
                            resulting | {"rationale": entry["rationale"]}
                        ),
                        "labels": ["queued"],
                    }
                )
            issue_mutations.append(
                {
                    "op": "add_comment",
                    "issue": entry["issue"],
                    "body": (
                        "Split by the protobot-coordinator into "
                        f"{len(entry['resulting_issues'])} new issue(s): "
                        f"{entry['rationale']}"
                    ),
                }
            )
        elif action == "combine":
            for resulting in entry["resulting_issues"]:
                issue_mutations.append(
                    {
                        "op": "create_issue",
                        "title": resulting["intent"],
                        "body": _issue_body(
                            resulting | {"rationale": entry["rationale"]}
                        ),
                        "labels": ["queued"],
                    }
                )
            for source_issue in entry["source_issues"]:
                issue_mutations.append(
                    {
                        "op": "add_comment",
                        "issue": source_issue,
                        "body": (
                            "Combined by the protobot-coordinator with "
                            f"{[n for n in entry['source_issues'] if n != source_issue]}: "
                            f"{entry['rationale']}"
                        ),
                    }
                )
        else:  # supersede
            number = entry["issue"]
            replacement_issues = list(entry.get("replacement_issues", []))
            target_set = {number, *replacement_issues}
            reviewer_links = reviewer_links_for_issue(
                target_set,
                proposal.get("reviewer_routing", []),
                snapshot.get("review_comments", []),
            )
            settled_err = check_settled_status(
                target_set, open_pull_requests, live_runs
            )
            if settled_err is None:
                closure_candidates.append(
                    {
                        "issue": number,
                        "reason": "supersede",
                        "replacement_issues": replacement_issues,
                        "rationale": entry["rationale"],
                        "reviewer_links": reviewer_links,
                    }
                )
            else:
                deferred.append(
                    {
                        "issue": number,
                        "reason": (
                            f"deferring closure until it settles ({settled_err})"
                        ),
                    }
                )

    for entry in proposal.get("reviewer_routing", []):
        if entry.get("token") != "review-intent-gap":
            continue
        if entry["source_issue_action"] == "open":
            issue_mutations.append(
                {
                    "op": "create_issue",
                    "title": entry["summary"][:120],
                    "body": (
                        f"Reviewer routing `review-intent-gap` on pull request "
                        f"#{entry['pull_request']} ({entry['review_comment_url']}):\n\n"
                        f"{entry['summary']}"
                    ),
                    "labels": [],
                }
            )
        else:
            issue_mutations.append(
                {
                    "op": "add_comment",
                    "issue": entry["linked_source_issue"],
                    "body": (
                        "Reviewer routing `review-intent-gap` on pull request "
                        f"#{entry['pull_request']} ({entry['review_comment_url']}) links here:\n\n"
                        f"{entry['summary']}"
                    ),
                }
            )

    return {
        "issue_mutations": issue_mutations,
        "closure_candidates": closure_candidates,
        "deferred": deferred,
    }


def build_status_comment(
    proposal: dict[str, Any],
    plan: dict[str, Any],
    applied: list[dict[str, Any]],
    state_digest: str,
    api_errors: list[str] | None = None,
) -> str:
    """Build the coordinator status-issue summary comment, carrying the digest marker.

    `.fullsend/scripts/pre-protobot-coordinator.sh` and `.fullsend/README.md`
    ("Staged-state digest and early exit") already document this marker
    convention and defer indefinitely until a write-privileged stage posts
    one; this is that stage.
    """
    lines = ["## protobot-coordinator run summary", ""]
    lines.append(f"- Evaluated main commit: `{proposal['evaluated_main_sha']}`")
    lines.append(f"- Mutations applied: {len(applied)}")
    lines.append(f"- Mutations deferred: {len(plan.get('deferred', []))}")
    if api_errors:
        lines.append(f"- API verification failures: {len(api_errors)}")
    gap_accounting = proposal.get("gap_accounting", [])
    if gap_accounting:
        lines.append("")
        lines.append("### Gap accounting")
        for entry in gap_accounting:
            lines.append(
                f"- `{entry['requirement_id']}`: {entry['disposition']}"
                + (
                    f" (issue #{entry['managed_issue']})"
                    if entry.get("managed_issue")
                    else ""
                )
            )
    unresolved_items = proposal.get("unresolved_items", [])
    if unresolved_items:
        lines.append("")
        lines.append("### Unresolved items")
        for entry in unresolved_items:
            lines.append(
                f"- {entry['item_type']} `{entry['reference']}`: {entry['details']}"
            )
    if api_errors:
        lines.append("")
        lines.append("### API verification failures")
        for err in api_errors:
            lines.append(f"- {err}")
    if proposal.get("partial"):
        lines.append("")
        lines.append(f"Planning was partial: {proposal['partial_reason']}")
    lines.append("")
    if state_digest:
        lines.append(f"{STATUS_DIGEST_MARKER_PREFIX}{state_digest} -->")
    return "\n".join(lines)


def build_closure_comment(
    evaluated_main_sha: str,
    evidence_report_link: str | None,
    reviewer_links: list[str],
    rationale: str,
) -> str:
    """Build the closure comment recording the evaluated SHA and supporting links.

    docs/architecture.md, "Completion and closure": "Record the evaluated
    SHA and supporting evidence and reviewer links in the closure rationale
    or comment."
    """
    lines = [
        (
            "Closed by the protobot-coordinator, evaluated at main commit "
            f"`{evaluated_main_sha}`."
        ),
        "",
        f"Rationale: {rationale}",
    ]
    if evidence_report_link:
        lines.append(f"Commit checks: {evidence_report_link}")
    if reviewer_links:
        lines.append("Reviewer adequacy: " + ", ".join(reviewer_links))
    return "\n".join(lines)


def _cmd_plan(args: argparse.Namespace) -> int:
    try:
        from validate_coordinator_proposal import validate_proposal
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.validate_coordinator_proposal import validate_proposal

    proposal = json.loads(args.proposal.read_text(encoding="utf-8"))
    schema_errors = validate_proposal(proposal)
    if schema_errors:
        for error in schema_errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    snapshot = load_snapshot(args.snapshot_dir)

    precondition_errors = check_preconditions(proposal, snapshot, args.status_issue)
    if precondition_errors:
        for error in precondition_errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    plan = build_plan(proposal, snapshot, args.status_issue)
    plan["evaluated_main_sha"] = proposal["evaluated_main_sha"]
    plan["state_digest"] = snapshot.get("state_digest", "")
    print(json.dumps(plan, indent=2))
    return 0


def _cmd_status_comment(args: argparse.Namespace) -> int:
    proposal = json.loads(args.proposal.read_text(encoding="utf-8"))
    plan = json.loads(args.plan.read_text(encoding="utf-8"))
    applied = json.loads(args.applied.read_text(encoding="utf-8"))
    api_errors: list[str] = []
    if args.api_errors_file and args.api_errors_file.exists():
        api_errors = [
            line.strip()
            for line in args.api_errors_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    print(
        build_status_comment(
            proposal, plan, applied, args.state_digest, api_errors=api_errors
        )
    )
    return 0


def _cmd_closure_comment(args: argparse.Namespace) -> int:
    print(
        build_closure_comment(
            args.evaluated_sha,
            args.evidence_link,
            args.reviewer_link or [],
            args.rationale,
        )
    )
    return 0


def _cmd_check_settled(args: argparse.Namespace) -> int:
    issues = {args.issue, *(args.replacement_issue or [])}
    try:
        pulls_text = args.pulls_file.read_text(encoding="utf-8").strip()
        pulls_data = json.loads(pulls_text) if pulls_text else []
    except (OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"could not parse pulls JSON from {args.pulls_file}: {exc}\n")
        return 1
    try:
        runs_text = args.runs_file.read_text(encoding="utf-8").strip()
        runs_data = json.loads(runs_text) if runs_text else []
    except (OSError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"could not parse runs JSON from {args.runs_file}: {exc}\n")
        return 1

    pulls = pulls_data if isinstance(pulls_data, list) else []
    if isinstance(runs_data, dict):
        runs = runs_data.get("workflow_runs", [])
    elif isinstance(runs_data, list):
        runs = runs_data
    else:
        runs = []

    error = check_settled_status(issues, pulls, runs)
    if error:
        sys.stderr.write(f"{error}\n")
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan_parser = subparsers.add_parser(
        "plan", help="validate a proposal and emit its mutation plan as JSON"
    )
    plan_parser.add_argument("--proposal", type=Path, required=True)
    plan_parser.add_argument("--snapshot-dir", type=Path, required=True)
    plan_parser.add_argument("--status-issue", type=int, required=True)
    plan_parser.set_defaults(func=_cmd_plan)

    status_parser = subparsers.add_parser(
        "status-comment", help="render the coordinator status-issue summary comment"
    )
    status_parser.add_argument("--proposal", type=Path, required=True)
    status_parser.add_argument("--plan", type=Path, required=True)
    status_parser.add_argument("--applied", type=Path, required=True)
    status_parser.add_argument("--state-digest", default="")
    status_parser.add_argument("--api-errors-file", type=Path, default=None)
    status_parser.set_defaults(func=_cmd_status_comment)

    closure_parser = subparsers.add_parser(
        "closure-comment", help="render an issue closure comment"
    )
    closure_parser.add_argument("--evaluated-sha", required=True)
    closure_parser.add_argument("--evidence-link", default=None)
    closure_parser.add_argument("--reviewer-link", action="append", default=[])
    closure_parser.add_argument("--rationale", required=True)
    closure_parser.set_defaults(func=_cmd_closure_comment)

    settled_parser = subparsers.add_parser(
        "check-settled", help="verify an issue and its replacements are settled"
    )
    settled_parser.add_argument("--issue", type=int, required=True)
    settled_parser.add_argument(
        "--replacement-issue", type=int, action="append", default=[]
    )
    settled_parser.add_argument("--pulls-file", type=Path, required=True)
    settled_parser.add_argument("--runs-file", type=Path, required=True)
    settled_parser.set_defaults(func=_cmd_check_settled)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
