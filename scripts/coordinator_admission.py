#!/usr/bin/env python3
"""Deterministic admission planning for the trusted coordinator post-script.

Implements [Scoped parallel admission and assignment
lifetime](../Architecture.md#scoped-parallel-admission-and-assignment-lifetime)
(issue #370). This is separate from, and runs independently of, the
proposal-driven wrapper in `scripts/coordinator_mutations.py`: admission acts
on the staged GitHub state alone (which managed issues are `queued` or
`assignment-active`, their requirement/dependency scope, and the latest main
evidence report), not on the coordinator agent's proposal for this run. A
run with an empty or even schema-invalid proposal must still dispatch
previously queued work and must still react to a newly red main -- neither
depends on the model producing anything at all. Like its sibling, this
module never calls the GitHub API itself; it is pure, network-free logic
over the credential-free snapshot
`.fullsend/scripts/pre-protobot-coordinator.sh` stages
(`.fullsend-coordinator-snapshot/`), so it is unit-testable without a live
repository.

Scope decisions, recorded here rather than in `Architecture.md` because
they are implementation detail, not specification (the same convention
`.fullsend/README.md` and this module's sibling use):

* A managed issue is any open, non-pull-request issue (other than the
  excluded coordinator status issue) carrying one of the coordination
  labels `queued`, `ready-to-code`, `needs-replan`, or `superseded`, or
  carrying `assignment-active` (an issue can end up with only
  `assignment-active` if the second label write of a dispatch fails, and
  its requirement IDs must still be claimed and paused in that state).
  Its requirement and dependency scope is parsed from its body
  (`scripts/parse_managed_issue_scope.py`) using the same
  `Requirements:`/`Dependencies:` convention
  `scripts/coordinator_mutations.py`'s `_issue_body` renders. Requirement
  IDs are held to `REQUIREMENT_ID_PATTERN`; an issue whose body has no
  valid `Requirements:` line (no body, no line, or an ID outside the
  pattern) is kept in the graph for dependency and cycle detection but is
  never dispatched and claims nothing, and an active assignment in that
  state fails closed: ordinary dispatch and repair intake halt until a
  human repairs its body.
* Issues named in the run's `--skip-issue` set (targeted by the run's
  coordinator proposal, read only after it passes schema validation)
  stay in the dependency graph -- they block their dependents, lie on
  cycles, and claim their active assignments' requirement IDs. The skip
  suppresses only mutations aimed at them (cycle relabels, dispatch,
  fold, repair rewrite or dispatch), with one exception: the red-main
  pause (`needs-replan`) is still applied to a skipped active assignment
  holding a failing requirement, because pausing cannot race the
  proposal's own rewrite.
* The single serialized red-main repair assignment is identified by a
  dedicated `repair-assignment` label *and* the admission marker this
  module writes into its own repair issues. A `repair-assignment`-labeled
  issue without the marker is reported as a conflict and never rewritten,
  dispatched, or folded into. If more than one open issue carries both
  (which correct operation never produces), the lowest-numbered one is
  treated as *the* repair issue and the rest are reported as conflicts
  and left alone; resolving the conflict is a human or a later run's
  job, not an automatic one.
* A stale `repair-assignment` issue whose repair is no longer needed
  (main evidence green or unknown) is reported in the run's notes; it is
  never auto-closed -- retirement is a human decision (close it as
  superseded by the merged fix, or let the ordinary supersede flow close
  it).
* Evidence-driven completion closure (Architecture.md, "Completion
  and closure": "A managed issue closes only when every still-active
  scoped requirement has adequate tests that all execute and pass in the
  ordinary latest-main report"; REQ-COORD-00022, REQ-COORD-00023) considers only
  `assignment-active` issues -- a `queued` issue is ordinary dispatch
  work regardless of what its scoped requirement IDs currently show,
  never a closure candidate. It excludes a `repair-assignment` issue
  (retirement is the human decision above, not a mechanical one), a
  cyclic issue, an issue targeted by this run's validated proposal
  (proposal-skipped; an issue the run validated proposal targets is never a
  completion candidate), an issue whose label set intersects
  `{"needs-replan", "superseded"}` (already flagged for human or
  coordinator replanning, or superseded; auto-closing as completed would
  conflict with or bypass that review), and a torn-coordination-label
  issue (`is_torn`; issue #1026) regardless of which coordination labels
  are torn -- `_managed_issues`'s docstring covers why a scalar
  `coordination_label` cannot represent that state. An issue whose scope
  cannot be verified, or that claims no requirements, is never a
  candidate -- there is nothing to verify as "every scoped requirement
  passing". It reuses
  the same `closure_candidates` shape
  (`reason: "completion"`) and the live main-HEAD recheck, settled
  recheck, and evaluated-SHA/evidence/reviewer-link comment mechanics the
  post-script already applies to `supersede` and `repair-fold`
  candidates -- an unsettled candidate (live run or open pull request
  linked, or when settledness cannot be confirmed from the staged
  snapshot) is reported as deferred, the same as those two. Completion
  closure is evaluated before red-main repair and ordinary queued admission,
  independent of whether main is red elsewhere, and runs even when ordinary
  dispatch and repair intake are halted fail-closed by an active assignment
  with unverifiable scope.
* Source-issue closure (Architecture.md, "Completion and closure":
  "Source issues auto-close when the system verifies that every approved source
  ask is adequately implemented on current main or has an explicit
  human-approved exclusion"; REQ-COORD-00024, REQ-COORD-00034) decides closure
  from the staged `source-ask-inventory.json` alone -- the combined
  inventory of every discovered ask of both kinds (`exclusion`:
  human-approved, verified by trusted preflight; `requirements`:
  requirement-mapped) with its per-item verdict. An ask is verified as
  adequately implemented when every requirement ID it names is `passing`
  in a `complete` latest-main evidence report (the requirements half is
  built by `scripts/verify_source_requirements.py`, the exclusion half by
  `scripts/verify_source_exclusions.py`); the coordinator agent's own
  assertion that an ask is satisfied is never consulted. Source issues
  are open, non-pull-request, non-status issues; an issue that is also
  managed (carries coordination labels or is assignment-active) is not
  source-closed -- managed closure rules apply, and the same inventory
  gate applies to a managed issue's own completion closure: an approved
  ask attributed to a managed issue that is not verified blocks its
  completion closure too. An issue named in this run's `--skip-issue` set
  is never source-closed this run, and an unsettled source issue (live
  run or open pull request linked via the `agent/<N>-`/`issue/<N>-`
  branch convention) defers closure, the same machinery completion
  closure uses. A source issue closes only when every inventory entry
  naming it is verified; any unverified ask keeps it open. A missing or
  unreadable inventory fails the source-issue closure pass closed (no
  `source-completion` candidate is emitted and a note records it; the
  preflight logs the same when its merged-PR search failed); a malformed
  inventory or an inventory with an unattributable ask withholds every
  adequacy-asserting candidate (`completion` and `source-completion`).
  Retirement-style closures (`supersede`, `repair-fold`) do not assert
  adequate implementation and are not gated by the inventory.
  Verified source issues emit `reason: "source-completion"` closure
  candidates, reusing the evaluated-SHA/evidence/reviewer-link comment
  mechanics completion closure uses; the post-script treats them like
  `completion` (state_reason=completed, coordination labels cleared).
* Dispatch applies two labels together (`assignment-active` and the
  coordination label `ready-to-code`, replacing `queued`) as one
  `admit_issue` mutation op; the post-script applies both with the same
  App-token-equivalent write role the rest of its restricted issue-label API
  already uses (Appendix C, "Trusted state and credential boundary").
* Folding a settled, red-main-paused active assignment into the repair issue
  reuses the existing `supersede` closure mechanics (live main-HEAD
  recheck, settled recheck, evaluated-SHA/evidence/reviewer-link comment)
  the post-script already applies to `closure_candidates`
  (`scripts/coordinator_mutations.py`, #369): this module emits
  `closure_candidates` entries in the same shape.
* While a repair issue is `assignment-active` (dispatched), its scope is not
  rewritten even if newly-failing requirement IDs appear -- the same
  queued-only rewrite rule `scripts/coordinator_mutations.py` applies to
  ordinary proposal-driven rewrites. Those newly-failing IDs remain
  uncovered by any assignment until the active repair settles; ordinary
  dispatch stays halted in the meantime because main is still red, so this
  does not admit conflicting work.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

try:
    from coordinator_mutations import (
        check_settled_status,
        load_snapshot,
        reviewer_links_for_issue,
    )
    from parse_managed_issue_scope import SCOPE_STATUS_OK, parse_scope
    from validate_coordinator_proposal import (
        ASSIGNMENT_ACTIVE_LABEL,
        COORDINATION_LABELS,
        is_managed_issue,
    )
    from verify_source_exclusions import matches_ask_id
except ImportError:  # imported as ``scripts.<module>``
    from scripts.coordinator_mutations import (
        check_settled_status,
        load_snapshot,
        reviewer_links_for_issue,
    )
    from scripts.parse_managed_issue_scope import SCOPE_STATUS_OK, parse_scope
    from scripts.validate_coordinator_proposal import (
        ASSIGNMENT_ACTIVE_LABEL,
        COORDINATION_LABELS,
        is_managed_issue,
    )
    from scripts.verify_source_exclusions import matches_ask_id

# COORDINATION_LABELS and ASSIGNMENT_ACTIVE_LABEL (imported above from the
# canonical scripts/validate_coordinator_proposal.py, issue #1024) are
# re-exported as module attributes of this name by the import itself, so
# existing callers of ``coordinator_admission.COORDINATION_LABELS`` /
# ``coordinator_admission.ASSIGNMENT_ACTIVE_LABEL`` keep working unchanged.
REPAIR_LABEL = "repair-assignment"
REPAIR_ADMISSION_MARKER = "_(protobot-coordinator admission)_"


def _coordination_state(labels: set[str]) -> tuple[str | None, bool, list[str]]:
    """Classify *labels*' coordination state.

    Returns ``(coordination_label, is_torn, torn_labels)``. ``is_torn`` is
    True when *labels* carries more than one `COORDINATION_LABELS` member;
    `_managed_issues`'s docstring explains why ``coordination_label`` is
    then ``None`` rather than a scalar pick (issue #1026). ``torn_labels``
    holds every coordination label present, sorted, for reporting; it is
    empty when not torn.
    """
    coordination_labels = labels & COORDINATION_LABELS
    is_torn = len(coordination_labels) > 1
    if is_torn:
        return None, True, sorted(coordination_labels)
    if coordination_labels:
        return min(coordination_labels), False, []
    return None, False, []


def _managed_issues(
    open_issues: list[dict[str, Any]], status_issue_number: int
) -> dict[int, dict[str, Any]]:
    """Return ``{issue_number: {labels, coordination_label, is_torn, torn_labels, requirements, dependencies, scope_status, body}}``.

    A managed issue is any open, non-pull-request issue (other than the
    excluded coordinator status issue) carrying a recognized coordination
    label *or* `assignment-active` -- an issue can end up with only
    `assignment-active` if the second label write of a dispatch fails, and
    its requirement IDs must still be claimed and paused in that state.
    Malformed state (more than one coordination label, ``is_torn``) still
    admits the issue to the graph so cycle/overlap detection can see it,
    but ``coordination_label`` is set to ``None`` rather than
    deterministically picking one label: a scalar pick (issue #1026) left
    scalar-equality admission checks (``coordination_label == "queued"``)
    free to treat a torn issue as validly in that state whenever the
    alphabetically smallest coordination label happened to match, which
    silently admitted and dispatched torn issues such as
    ``["queued", "ready-to-code"]``. ``None`` structurally prevents any
    scalar-equality admission check from matching a torn issue; callers
    use ``is_torn``/``torn_labels`` to detect and report the torn state
    instead.

    ``scope_status`` records how `parse_scope` read the body. An issue
    whose scope cannot be verified stays in the graph (its dependencies
    still block dependents and it still lies on cycles) but is never
    dispatched and its requirements are never claimed; the caller fails
    closed (see `build_admission_plan`).
    """
    managed: dict[int, dict[str, Any]] = {}
    for issue in open_issues:
        number = issue.get("number")
        if number is None or number == status_issue_number:
            continue
        if issue.get("pull_request"):
            continue
        labels = set(issue.get("labels") or [])
        if not is_managed_issue(labels):
            continue
        coordination_label, is_torn, torn_labels = _coordination_state(labels)
        scope = parse_scope(issue.get("body"))
        managed[number] = {
            "labels": labels,
            "coordination_label": coordination_label,
            "is_torn": is_torn,
            "torn_labels": torn_labels,
            "requirements": set(scope["requirements"]),
            "dependencies": list(scope["dependencies"]),
            "scope_status": scope["status"],
            "body": issue.get("body") or "",
        }
    return managed


def find_dependency_cycles(managed: dict[int, dict[str, Any]]) -> set[int]:
    """Return the set of managed issue numbers that lie on a dependency cycle.

    An edge runs from an issue to each dependency it names that is itself a
    managed issue; a dependency on an issue outside the managed set (closed,
    or not a managed issue) is treated as already finished and contributes
    no edge. Uses a standard white/gray/black DFS, recording every node on
    the current recursion stack between a revisited gray ancestor and the
    current node (inclusive) as cyclic, so disjoint and overlapping cycles
    are all captured in one pass.
    """
    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[int, int] = dict.fromkeys(managed, WHITE)
    stack: list[int] = []
    cyclic: set[int] = set()

    def visit(node: int) -> None:
        color[node] = GRAY
        stack.append(node)
        for dependency in managed[node]["dependencies"]:
            if dependency not in managed:
                continue
            if color[dependency] == WHITE:
                visit(dependency)
            elif color[dependency] == GRAY:
                index = stack.index(dependency)
                cyclic.update(stack[index:])
        stack.pop()
        color[node] = BLACK

    for node in sorted(managed):
        if color[node] == WHITE:
            visit(node)
    return cyclic


def _flagged_or_torn(info: dict[str, Any]) -> bool:
    """True when *info* is already flagged for review or carries torn labels.

    Excludes an `assignment-active` issue already carrying `needs-replan`
    or `superseded` (human or coordinator review pending -- auto-closing
    would conflict with or bypass it) from evidence-driven completion
    closure, as well as any torn-coordination-label state (`is_torn`,
    issue #1026): a scalar `coordination_label` cannot represent a torn
    issue, but the raw label set can still carry `needs-replan` or
    `superseded` alongside another coordination label, and a torn pair
    carrying neither (e.g. ``["queued", "ready-to-code"]``) is caught only
    by `is_torn`.
    """
    return bool(info["labels"] & {"needs-replan", "superseded"}) or info["is_torn"]


def failing_requirement_ids(evidence_report: dict[str, Any]) -> set[str]:
    """Return the failing requirement IDs of a *complete* evidence report.

    Architecture.md, "Repository-owned coordinator and Fullsend
    integration": "Missing, incomplete, or infrastructure or
    collection-error evidence is unknown and cannot support closure or
    evidence-driven admission." An incomplete report therefore never
    triggers red-main repair; it is simply unknown, not red.
    """
    if evidence_report.get("status") != "complete":
        return set()
    return {
        requirement["requirement_id"]
        for requirement in evidence_report.get("requirements", [])
        if requirement.get("status") == "failing"
    }


def passing_requirement_ids(evidence_report: dict[str, Any]) -> set[str]:
    """Return the requirement IDs with adequate passing evidence.

    Architecture.md, "Completion and closure": a requirement has
    "adequate tests that all execute and pass in the ordinary latest-main
    report" only when the per-requirement evidence status is ``passing``.
    Mirrors `failing_requirement_ids`: an incomplete report is unknown, not
    passing, and never supports closure ("Repository-owned coordinator and
    Fullsend integration": "Missing, incomplete, or infrastructure or
    collection-error evidence is unknown and cannot support closure or
    evidence-driven admission.").
    """
    if evidence_report.get("status") != "complete":
        return set()
    return {
        requirement["requirement_id"]
        for requirement in evidence_report.get("requirements", [])
        if requirement.get("status") == "passing"
    }


def _source_closure_rationale(issue_number: int, items: list[dict[str, Any]]) -> str:
    """Return the closure-comment rationale for a source issue.

    *items* are the verified inventory entries naming ``issue_number``.
    The rationale names which clause authorized the closure -- the
    evidence-report check for requirement-mapped asks, the trusted-preflight
    exclusion check for exclusion-mapped asks -- so the closure comment is
    self-describing in the issue's timeline.
    """
    clauses = []
    passing_reqs = sorted(
        {
            req_id
            for ask in items
            if ask.get("kind") == "requirements"
            for req_id in (ask.get("requirements") or [])
        }
    )
    if any(ask.get("kind") == "requirements" for ask in items):
        clause = (
            "each requirement-mapped ask names only requirement IDs passing "
            "in the complete latest-main evidence report"
        )
        if passing_reqs:
            clause += f" ({', '.join(passing_reqs)})"
        clauses.append(clause)
    if any(ask.get("kind") == "exclusion" for ask in items):
        clauses.append(
            "each exclusion-mapped ask has a human-approved exclusion "
            "verified by trusted preflight"
        )
    return (
        f"Every approved ask of source issue #{issue_number} is verified: "
        + "; ".join(clauses)
        + "."
    )


def _source_reviewer_links(
    snapshot: dict[str, Any], issue_number: int, items: list[dict[str, Any]]
) -> list[str]:
    """Combine issue-mention and ask-ID-mention reviewer links, order-deduped."""
    review_comments = snapshot.get("review_comments") or []
    links = reviewer_links_for_issue({issue_number}, [], review_comments)
    ask_refs = {
        (str(ask.get("ask_id")), ask.get("pull_request"))
        for ask in items
        if ask.get("ask_id")
    }
    for comment in review_comments:
        url = comment.get("html_url")
        body = comment.get("body") or ""
        if not url or url in links:
            continue
        # Ask-ID-only matches count as adequacy links only for comments
        # posted on the pull request the ask originates from; an ask ID
        # reused on an unrelated pull request is not evidence for this
        # source issue.
        for ask_id, ask_pr in ask_refs:
            if ask_pr is not None and comment.get("pull_request_number") != ask_pr:
                continue
            if matches_ask_id(ask_id, body):
                links.append(url)
                break
    # Exclusion-mapped asks carry the verified approval URL in the
    # inventory's `link` field (an issue comment or review summary, not an
    # inline review comment). Preflight verified that approval before this
    # point, so record it as closure evidence too; at the call site every
    # item is verified.
    for ask in items:
        if ask.get("kind") != "exclusion":
            continue
        url = ask.get("link")
        if url and url not in links:
            links.append(url)
    return list(dict.fromkeys(links))


def _group_inventory_by_issue(
    inventory: list[Any],
) -> tuple[dict[int, list[dict[str, Any]]], int]:
    """Group inventory entries by source issue.

    Returns ``(asks_by_issue, unattributable)``: ``asks_by_issue`` maps each
    integer source-issue number to its entries, and ``unattributable``
    counts entries that fail the shape checks (non-dict entries, missing or
    non-integer ``source_issue``, non-boolean ``verified``, non-string
    ``ask_id``, an unknown ``kind``, malformed ``requirements``, or a
    missing or non-integer ``pull_request``). A
    non-zero ``unattributable`` count withholds every adequacy-asserting
    closure candidate, so one unattributable ask fails the pass closed.
    """
    asks_by_issue: dict[int, list[dict[str, Any]]] = {}
    unattributable = 0
    for entry in inventory:
        if not isinstance(entry, dict):
            unattributable += 1
            continue
        issue_number = entry.get("source_issue")
        if not isinstance(issue_number, int) or isinstance(issue_number, bool):
            unattributable += 1
            continue
        if not isinstance(entry.get("verified"), bool) or not isinstance(
            entry.get("ask_id"), str
        ):
            unattributable += 1
            continue
        if entry.get("kind") not in ("exclusion", "requirements"):
            unattributable += 1
            continue
        requirements = entry.get("requirements")
        if requirements is not None and (
            not isinstance(requirements, list)
            or any(not isinstance(rid, str) for rid in requirements)
        ):
            unattributable += 1
            continue
        pull_request = entry.get("pull_request")
        if not isinstance(pull_request, int) or isinstance(pull_request, bool):
            unattributable += 1
            continue
        asks_by_issue.setdefault(issue_number, []).append(entry)
    return asks_by_issue, unattributable


def _source_issue_closure_candidates(
    snapshot: dict[str, Any],
    status_issue_number: int,
    skip_issues: set[int],
    managed: dict[int, dict[str, Any]],
    open_issues: list[dict[str, Any]],
    open_pull_requests: list[dict[str, Any]] | None,
    live_runs: list[dict[str, Any]] | None,
    *,
    inventory: Any,
    asks_by_issue: dict[int, list[dict[str, Any]]],
    unattributable: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Return ``(closure_candidates, notes)`` for verified source issues.

    Implements REQ-COORD-00024/REQ-COORD-00034 over the staged source-ask
    inventory; see this module's docstring, "Source-issue closure", for the
    scope decision. Fails closed when the inventory is absent or malformed.
    The inventory grouping is computed once in ``build_admission_plan`` and
    shared with the final adequacy-asserting closure gate.
    """
    notes: list[str] = []
    if inventory is None:
        notes.append(
            "source-ask inventory not staged or unreadable; source-issue "
            "closure not evaluated (fail closed)"
        )
        return [], notes
    if not isinstance(inventory, list):
        notes.append(
            "source-ask inventory is malformed; source-issue closure not "
            "evaluated (fail closed)"
        )
        return [], notes

    if unattributable:
        # Fail closed on the whole pass: an inventory entry that cannot be
        # attributed might hide an ask for any source issue, so no source
        # issue is closed from a partially readable inventory.
        notes.append(
            f"source-ask inventory: {unattributable} ask(s) are malformed "
            "and cannot be attributed; source-issue closure not evaluated "
            "(fail closed)"
        )
        return [], notes
    open_by_number = {
        issue.get("number"): issue
        for issue in open_issues
        if isinstance(issue.get("number"), int)
    }

    candidates: list[dict[str, Any]] = []
    for issue_number in sorted(asks_by_issue):
        items = asks_by_issue[issue_number]
        open_issue = open_by_number.get(issue_number)
        if open_issue is None:
            continue  # already closed; nothing to decide
        if open_issue.get("pull_request"):
            notes.append(
                f"source-ask inventory names #{issue_number}, which is a "
                "pull request, not a source issue"
            )
            continue
        if issue_number == status_issue_number:
            notes.append(
                f"source-ask inventory names status issue #{issue_number}; ignored"
            )
            continue
        if issue_number in managed:
            notes.append(
                f"source issue #{issue_number} is also managed; managed "
                "closure rules apply"
            )
            continue
        if issue_number in skip_issues:
            notes.append(
                f"source issue #{issue_number}: targeted by this run's "
                "coordinator proposal; not source-closed this run"
            )
            continue
        unverified = [ask for ask in items if not ask.get("verified")]
        if unverified:
            ask_ids = sorted(
                {str(ask.get("ask_id")) for ask in unverified if ask.get("ask_id")}
            )
            notes.append(
                f"source issue #{issue_number}: keeping open; "
                f"{len(unverified)} of {len(items)} approved ask(s) not "
                f"verified ({', '.join(ask_ids)}); agent assertions do not "
                "authorize closure"
            )
            continue
        settled_err = check_settled_status(
            {issue_number}, open_pull_requests, live_runs
        )
        if settled_err is not None:
            notes.append(
                f"source issue #{issue_number}: every approved ask is "
                f"verified, but settledness cannot be confirmed ({settled_err}); "
                "deferring source-issue closure"
            )
            continue
        candidates.append(
            {
                "issue": issue_number,
                "reason": "source-completion",
                "replacement_issues": [],
                "rationale": _source_closure_rationale(issue_number, items),
                "reviewer_links": _source_reviewer_links(snapshot, issue_number, items),
            }
        )
        notes.append(
            f"source issue #{issue_number}: all {len(items)} approved "
            "ask(s) verified; proposing source-completion closure"
        )
    return candidates, notes


def _find_repair_issue(
    managed: dict[int, dict[str, Any]],
) -> tuple[tuple[int, dict[str, Any]] | None, list[int]]:
    """Return ``((repair_number, info) | None, conflicts)``.

    A repair issue is identified by the `repair-assignment` label *and*
    the admission marker this module writes into its own repair issues (`_repair_issue_body`). A `repair-assignment`-labeled issue
    without the marker is not a repair assignment this module created; it
    is reported as a conflict and never rewritten, dispatched, or folded
    into. If more than one open issue carries both (which correct
    operation never produces), the lowest-numbered one is treated as *the*
    repair issue and the rest are reported as conflicts; resolving the
    conflict is a human or a later run's job, not an automatic one.
    """
    candidates: list[int] = []
    conflicts: list[int] = []
    for number, info in managed.items():
        if REPAIR_LABEL not in info["labels"]:
            continue
        if REPAIR_ADMISSION_MARKER in info["body"]:
            candidates.append(number)
        else:
            conflicts.append(number)
    conflicts = sorted(conflicts)
    if not candidates:
        return None, conflicts
    repair_number = min(candidates)
    conflicts.extend(number for number in sorted(candidates) if number != repair_number)
    return (repair_number, managed[repair_number]), sorted(conflicts)


def _repair_issue_body(requirement_ids: set[str]) -> str:
    lines = [
        "Intent: Repair the requirement(s) currently failing on main",
        "Requirements: " + ", ".join(sorted(requirement_ids)),
        "Dependencies: none",
        "Evidence links: none",
        "",
        (
            "Rationale: Automated red-main repair assignment. The latest main "
            "evidence report shows these requirement(s) failing; ordinary "
            "dispatch is halted until one pull request fixes them all and "
            "returns main to green."
        ),
        "",
        "_(protobot-coordinator admission)_",
    ]
    return "\n".join(lines)


def build_admission_plan(
    snapshot: dict[str, Any],
    status_issue_number: int,
    skip_issues: set[int] | None = None,
) -> dict[str, Any]:
    """Build the admission mutation plan from the staged snapshot alone.

    *skip_issues* names issue numbers this run's coordinator proposal
    already targets (any `managed_issue_proposals[].issue`/`source_issues[]`).
    Skipped issues stay in the dependency graph: they still lie on cycles,
    still block their dependents as unresolved dependencies, and still
    claim their requirement IDs as active assignments. What the skip
    suppresses is mutations aimed at the issue (cycle relabels, dispatch,
    fold, and repair-issue rewrite or dispatch) so a same-run race with a
    proposal-driven rewrite, relabel, or supersede cannot happen. The one
    exception is the red-main pause: a skipped active assignment holding a
    failing requirement is still paused (`needs-replan`), because pausing
    an assignment cannot race the proposal's own rewrite of it. The
    post-script passes this set only when the proposal itself passes
    schema validation; an absent or invalid proposal leaves it empty, so
    admission still runs to completion on its own.

    Fail closed: an open, non-pull-request issue other than the status
    issue that carries `assignment-active` but whose scope cannot be
    verified (no body, no `Requirements:` line, or an ID that does not
    match `REQUIREMENT_ID_PATTERN`) halts ordinary dispatch entirely and
    halts red-main repair creation, update, dispatch, and fold; the issue
    itself is paused (`needs-replan`) so a human can repair its scope.

    Returns ``{"evaluated_main_sha", "issue_mutations", "closure_candidates",
    "notes"}``. ``issue_mutations`` reuses `scripts/coordinator_mutations.py`'s
    `relabel_issue`/`create_issue`/`update_issue` op shapes, plus a new
    `admit_issue` op (``{"op": "admit_issue", "issue": N}``) the post-script
    applies by adding `assignment-active` and setting the coordination label
    to `ready-to-code`. ``closure_candidates`` reuses the same shape
    `scripts/coordinator_mutations.py`'s `build_plan` emits for `supersede`.
    """
    open_issues = snapshot.get("open_issues", [])
    open_pull_requests = snapshot.get("open_pull_requests")
    live_runs = snapshot.get("live_runs")
    evidence_report = snapshot.get("evidence_report", {})
    main_sha = snapshot.get("snapshot", {}).get("main_sha")

    managed = _managed_issues(open_issues, status_issue_number)

    mutations: list[dict[str, Any]] = []
    closure_candidates: list[dict[str, Any]] = []
    notes: list[str] = []

    skipped = set((skip_issues or set()) & managed.keys())
    if skipped:
        notes.append(
            f"skipping mutations on {sorted(skipped)}: already targeted by this "
            "run's coordinator proposal (kept in the dependency graph)"
        )

    cyclic = find_dependency_cycles(managed)
    for number in sorted(cyclic):
        info = managed[number]
        if number in skipped:
            notes.append(
                f"#{number}: dependency cycle not relabeled: targeted by this "
                "run's coordinator proposal; replan or fold it there"
            )
            continue
        if info["scope_status"] != SCOPE_STATUS_OK:
            # Not relabeled here; an unverifiable-scope active assignment is
            # paused in the fail-closed block below, and a queued one is
            # simply never dispatched.
            notes.append(
                f"#{number}: dependency cycle not relabeled: its scope could "
                f"not be verified ({info['scope_status']})"
            )
            continue
        if info["coordination_label"] == "needs-replan":
            continue
        mutations.append(
            {
                "op": "relabel_issue",
                "issue": number,
                "set_coordination_label": "needs-replan",
                "comment": (
                    "Flagged `needs-replan` by admission: this issue is part "
                    f"of a dependency cycle among {sorted(cyclic)}."
                ),
            }
        )
        notes.append(f"#{number}: dependency cycle -> needs-replan")

    active = {
        number: info
        for number, info in managed.items()
        if ASSIGNMENT_ACTIVE_LABEL in info["labels"]
    }
    claimed: set[str] = set()
    for info in active.values():
        claimed |= info["requirements"]

    unscoped_active = sorted(
        number
        for number, info in active.items()
        if info["scope_status"] != SCOPE_STATUS_OK
    )
    if unscoped_active:
        for number in unscoped_active:
            status = managed[number]["scope_status"]
            notes.append(
                f"failing closed: #{number} carries assignment-active but its "
                f"scope could not be verified ({status}); a human must repair "
                "its body before admission proceeds"
            )
            info = managed[number]
            if info["coordination_label"] != "needs-replan":
                mutations.append(
                    {
                        "op": "relabel_issue",
                        "issue": number,
                        "set_coordination_label": "needs-replan",
                        "comment": (
                            "Paused `needs-replan` by admission: carries "
                            "`assignment-active` but its scope could not be "
                            f"verified ({status}); a human must repair its "
                            "body. `assignment-active` is retained as the "
                            "scope reservation."
                        ),
                    }
                )

    # Evidence-driven completion closure (REQ-COORD-00022, REQ-COORD-00023):
    # an `assignment-active` issue whose every scoped requirement already has
    # adequate passing evidence is a closure candidate, independent of
    # whether main is currently red elsewhere -- see this module's docstring,
    # "Evidence-driven completion closure", for the full scope decision.
    passing_ids = passing_requirement_ids(evidence_report)
    completion_candidates = sorted(
        number
        for number, info in active.items()
        if info["scope_status"] == SCOPE_STATUS_OK
        and info["requirements"]
        and info["requirements"] <= passing_ids
        and REPAIR_LABEL not in info["labels"]
        and not _flagged_or_torn(info)
        and number not in skipped
        and number not in cyclic
    )
    for number in completion_candidates:
        info = active[number]
        requirements = sorted(info["requirements"])
        settled_err = check_settled_status({number}, open_pull_requests, live_runs)
        if settled_err is not None:
            notes.append(
                f"#{number}: every scoped requirement {requirements} has "
                "adequate passing evidence, but settledness cannot be "
                f"confirmed ({settled_err}); deferring completion closure "
                "until it settles"
            )
            continue
        # Completion-closure reviewer links come solely from the staged
        # review comments: the `reviewer_routing` list lives in the
        # proposal path, which never feeds this plan.
        reviewer_links = reviewer_links_for_issue(
            {number},
            [],
            snapshot.get("review_comments") or [],
        )
        closure_candidates.append(
            {
                "issue": number,
                "reason": "completion",
                "replacement_issues": [],
                "rationale": (
                    "Evidence-driven completion: every scoped requirement "
                    f"{requirements} has adequate tests that execute and pass "
                    "in the latest main evidence report."
                ),
                "reviewer_links": reviewer_links,
            }
        )
        notes.append(
            f"#{number}: every scoped requirement {requirements} has adequate "
            "passing evidence and is settled; proposing completion closure"
        )

    # Source-issue closure (REQ-COORD-00024, REQ-COORD-00034): a source
    # issue whose every approved ask is verified closes as
    # `source-completion` -- see this module's docstring, "Source-issue
    # closure", for the scope decision. Runs after completion closure and
    # before repair; independent of red-main state.
    # The inventory is grouped once and the grouping is reused by the
    # final adequacy gate below; do not regroup it there.
    source_inventory = snapshot.get("source_ask_inventory")
    if isinstance(source_inventory, list):
        asks_by_issue, inventory_unattributable = _group_inventory_by_issue(
            source_inventory
        )
    else:
        asks_by_issue, inventory_unattributable = {}, 0

    source_candidates, source_notes = _source_issue_closure_candidates(
        snapshot,
        status_issue_number,
        set(skip_issues or set()),
        managed,
        open_issues,
        open_pull_requests,
        live_runs,
        inventory=source_inventory,
        asks_by_issue=asks_by_issue,
        unattributable=inventory_unattributable,
    )
    closure_candidates.extend(source_candidates)
    notes.extend(source_notes)

    failing_ids = failing_requirement_ids(evidence_report)
    repair_issue, repair_conflicts = _find_repair_issue(managed)
    for number in repair_conflicts:
        notes.append(
            f"conflict: #{number} carries repair-assignment but lacks the "
            f"admission marker {REPAIR_ADMISSION_MARKER!r}; leaving it "
            "untouched and not treating it as a repair issue"
        )
    repair_skipped = repair_issue is not None and repair_issue[0] in skipped

    if failing_ids:
        notes.append(
            "main evidence reports failing requirement(s) "
            f"{sorted(failing_ids)}; halting ordinary dispatch"
        )
        unsettled_ids: set[str] = set()
        for number, info in active.items():
            if REPAIR_LABEL in info["labels"]:
                continue  # the repair assignment itself legitimately holds these
            overlap = info["requirements"] & failing_ids
            if not overlap:
                continue
            settled_err = check_settled_status({number}, open_pull_requests, live_runs)
            settled = settled_err is None
            # A skipped active assignment is paused too (not folded): pausing
            # cannot race this run's proposal, and the pause-then-fold rule
            # requires it.
            if info["coordination_label"] != "needs-replan":
                mutations.append(
                    {
                        "op": "relabel_issue",
                        "issue": number,
                        "set_coordination_label": "needs-replan",
                        "comment": (
                            "Paused `needs-replan` by admission: holds failing "
                            f"requirement(s) {sorted(overlap)} while main is red. "
                            "`assignment-active` is retained as the scope "
                            "reservation."
                        ),
                    }
                )
            if settled:
                if number in skipped:
                    notes.append(
                        f"#{number}: settled but not folded: targeted by this "
                        "run's coordinator proposal; fold it there"
                    )
                elif repair_skipped:
                    repair_number, _ = repair_issue
                    notes.append(
                        f"#{number}: settled but not folded into repair issue "
                        f"#{repair_number}: it is targeted by this run's "
                        "coordinator proposal"
                    )
                elif repair_issue is not None:
                    repair_number, repair_info = repair_issue
                    if unscoped_active:
                        notes.append(
                            f"#{number}: settled but not folded: repair intake "
                            "is halted until every active assignment's scope is "
                            "verifiable"
                        )
                    elif repair_info["is_torn"]:
                        notes.append(
                            f"#{number}: settled but not folded into repair "
                            f"issue #{repair_number}: torn coordination labels "
                            f"({repair_info['torn_labels']}); needs human or "
                            "coordinator review"
                        )
                    else:
                        closure_candidates.append(
                            {
                                "issue": number,
                                "reason": "repair-fold",
                                "replacement_issues": [repair_number],
                                "rationale": (
                                    f"Folded into red-main repair issue #{repair_number}: "
                                    f"holds failing requirement(s) {sorted(overlap)} and "
                                    "is settled (no live run or open pull request)."
                                ),
                                "reviewer_links": [],
                            }
                        )
                        notes.append(
                            f"#{number}: settled and folded into repair issue #{repair_number}"
                        )
                else:
                    notes.append(
                        f"#{number}: settled but no repair issue exists yet to fold "
                        "into; deferring"
                    )
            else:
                unsettled_ids |= overlap
                notes.append(
                    f"#{number}: paused, not yet settled ({settled_err}); its requirement(s) stay "
                    "with it until it settles"
                )

        repair_target_ids = failing_ids - unsettled_ids
        if unscoped_active:
            notes.append(
                "repair intake halted: active assignment(s) "
                f"{unscoped_active} have unverifiable scopes; no repair issue is "
                "created, updated, or dispatched until a human repairs them"
            )
        elif repair_target_ids:
            if repair_issue is None:
                mutations.append(
                    {
                        "op": "create_issue",
                        "title": "Red-main repair",
                        "body": _repair_issue_body(repair_target_ids),
                        "labels": ["queued", REPAIR_LABEL],
                    }
                )
                notes.append(
                    f"created repair issue covering {sorted(repair_target_ids)}"
                )
            else:
                repair_number, repair_info = repair_issue
                if repair_skipped:
                    notes.append(
                        f"repair issue #{repair_number} is targeted by this "
                        "run's coordinator proposal; not rewriting or "
                        "dispatching it"
                    )
                else:
                    torn = repair_info["is_torn"]
                    torn_labels = repair_info["torn_labels"]
                    if (
                        "queued" in repair_info["labels"]
                        or repair_info["coordination_label"] == "queued"
                    ) and repair_info["requirements"] != repair_target_ids:
                        if torn:
                            notes.append(
                                f"repair issue #{repair_number}: not updating scope: "
                                f"torn coordination labels ({torn_labels}); "
                                "needs human or coordinator review"
                            )
                        else:
                            mutations.append(
                                {
                                    "op": "update_issue",
                                    "issue": repair_number,
                                    "body": _repair_issue_body(repair_target_ids),
                                    "set_coordination_label": "queued",
                                }
                            )
                            notes.append(
                                f"updated repair issue #{repair_number} scope to "
                                f"{sorted(repair_target_ids)}"
                            )
                    effective_requirements = (
                        repair_target_ids or repair_info["requirements"]
                    )
                    if (
                        repair_number not in cyclic
                        and (
                            "queued" in repair_info["labels"]
                            or repair_info["coordination_label"] == "queued"
                        )
                        and repair_info["scope_status"] == SCOPE_STATUS_OK
                        and effective_requirements
                    ):
                        if torn:
                            notes.append(
                                f"repair issue #{repair_number}: not dispatched: "
                                f"torn coordination labels ({torn_labels}); "
                                "needs human or coordinator review"
                            )
                        else:
                            mutations.append(
                                {"op": "admit_issue", "issue": repair_number}
                            )
                            notes.append(f"dispatched repair issue #{repair_number}")
        elif repair_issue is None:
            notes.append(
                "every currently failing requirement is held by an unsettled "
                "paused assignment; no repair issue created yet"
            )
    else:
        if evidence_report.get("status") == "complete":
            notes.append("main evidence is green; ordinary dispatch proceeds")
        else:
            notes.append(
                "main evidence is unknown or incomplete; ordinary dispatch proceeds"
            )
        if repair_issue is not None:
            notes.append(
                f"repair issue #{repair_issue[0]} is still open although main "
                "evidence is not red; retire it (close it as superseded by the "
                "merged fix) or leave it to a human -- admission does not "
                "auto-close it"
            )
        if unscoped_active:
            notes.append(
                "ordinary dispatch halted: active assignment(s) "
                f"{unscoped_active} have unverifiable scopes; a human must "
                "repair their bodies before admission dispatches anything"
            )
        else:
            candidates: list[int] = []
            for number, info in sorted(managed.items()):
                if (
                    (
                        "queued" in info["labels"]
                        or info["coordination_label"] == "queued"
                    )
                    and number not in cyclic
                    and REPAIR_LABEL not in info["labels"]
                ):
                    if info["is_torn"]:
                        notes.append(
                            f"#{number}: not dispatched: torn coordination labels "
                            f"({info['torn_labels']}); needs human or coordinator "
                            "review"
                        )
                    else:
                        candidates.append(number)
            for number in candidates:
                info = managed[number]
                if number in skipped:
                    notes.append(
                        f"#{number}: not dispatched: targeted by this run's "
                        "coordinator proposal"
                    )
                    continue
                if info["scope_status"] != SCOPE_STATUS_OK:
                    notes.append(
                        f"#{number}: skipped: no valid scope "
                        f"({info['scope_status']}); not dispatched"
                    )
                    continue
                unresolved = [d for d in info["dependencies"] if d in managed]
                if unresolved:
                    notes.append(f"#{number}: dependency-blocked by {unresolved}")
                    continue
                overlap = info["requirements"] & claimed
                if overlap:
                    notes.append(
                        f"#{number}: requirement(s) {sorted(overlap)} already held by "
                        "an active assignment; not dispatched"
                    )
                    continue
                mutations.append({"op": "admit_issue", "issue": number})
                claimed |= info["requirements"]
                notes.append(f"#{number}: admitted (assignment-active + ready-to-code)")

    # Inventory gate on adequacy-asserting closures: any unverified ask
    # attributed to an issue withholds the `completion`/`source-completion`
    # closure for that issue (fail closed). A malformed inventory, or any
    # ask that cannot be attributed to a source issue, withholds EVERY
    # adequacy-asserting candidate (fail closed). A missing inventory
    # withholds nothing here; only the source pass fails closed on it.
    # Retirement-style closures (`supersede`, `repair-fold`) do not assert
    # adequate implementation and pass through.
    inventory_unusable = (
        snapshot.get("source_ask_inventory") is not None
        and not isinstance(snapshot.get("source_ask_inventory"), list)
    ) or inventory_unattributable > 0
    if inventory_unusable:
        closure_candidates = [
            candidate
            for candidate in closure_candidates
            if candidate["reason"] not in ("completion", "source-completion")
        ]
        notes.append(
            "source-ask inventory is unusable for closure decisions; "
            "withholding every adequacy-asserting closure candidate "
            "(fail closed)"
        )
    else:
        gated_candidates = []
        for candidate in closure_candidates:
            if candidate["reason"] not in ("completion", "source-completion"):
                gated_candidates.append(candidate)
                continue
            unverified = [
                ask
                for ask in asks_by_issue.get(candidate["issue"], [])
                if not ask.get("verified")
            ]
            if unverified:
                unverified_ids = sorted(
                    {str(ask.get("ask_id")) for ask in unverified if ask.get("ask_id")}
                )
                notes.append(
                    f"#{candidate['issue']}: closure candidate withheld: "
                    f"{len(unverified)} approved ask(s) not verified "
                    f"({', '.join(unverified_ids)}); keeping open"
                )
                continue
            gated_candidates.append(candidate)
        closure_candidates = gated_candidates

    return {
        "evaluated_main_sha": main_sha,
        "issue_mutations": mutations,
        "closure_candidates": closure_candidates,
        "notes": notes,
    }


def _cmd_plan(args: argparse.Namespace) -> int:
    snapshot = load_snapshot(args.snapshot_dir)
    plan = build_admission_plan(
        snapshot, args.status_issue, skip_issues=set(args.skip_issue)
    )
    print(json.dumps(plan, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    plan_parser = subparsers.add_parser(
        "plan", help="build the admission mutation plan from the staged snapshot"
    )
    plan_parser.add_argument("--snapshot-dir", type=Path, required=True)
    plan_parser.add_argument(
        "--skip-issue",
        type=int,
        action="append",
        default=[],
        help="issue number this run's coordinator proposal already targets",
    )
    plan_parser.add_argument("--status-issue", type=int, required=True)
    plan_parser.set_defaults(func=_cmd_plan)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
