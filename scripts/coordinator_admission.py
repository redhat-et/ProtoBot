#!/usr/bin/env python3
"""Deterministic admission planning for the trusted coordinator post-script.

Implements [Scoped parallel admission and assignment
lifetime](../docs/architecture.md#scoped-parallel-admission-and-assignment-lifetime)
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

Scope decisions, recorded here rather than in `docs/architecture.md` because
they are implementation detail, not specification (the same convention
`.fullsend/README.md` and this module's sibling use):

* A managed issue is any open, non-pull-request issue (other than the
  excluded coordinator status issue) carrying one of the coordination
  labels `queued`, `ready-to-code`, `needs-replan`, or `superseded`. Its
  requirement and dependency scope is parsed from its body
  (`scripts/parse_managed_issue_scope.py`) using the same
  `Requirements:`/`Dependencies:` convention
  `scripts/coordinator_mutations.py`'s `_issue_body` renders. An issue whose
  body does not follow that convention parses to an empty scope rather than
  failing the run.
* The single serialized red-main repair assignment is identified by a
  dedicated `repair-assignment` label, applied only by this module. If more
  than one open issue carries it (which correct operation never produces),
  the lowest-numbered one is treated as *the* repair issue and the rest are
  left alone with a note; resolving the conflict is a human or a later run's
  job, not an automatic one.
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
    from coordinator_mutations import check_settled_status, load_snapshot
    from parse_managed_issue_scope import parse_scope
except ImportError:  # imported as ``scripts.<module>``
    from scripts.coordinator_mutations import check_settled_status, load_snapshot
    from scripts.parse_managed_issue_scope import parse_scope

COORDINATION_LABELS = frozenset(
    {"queued", "ready-to-code", "needs-replan", "superseded"}
)
ASSIGNMENT_ACTIVE_LABEL = "assignment-active"
REPAIR_LABEL = "repair-assignment"


def _managed_issues(
    open_issues: list[dict[str, Any]], status_issue_number: int
) -> dict[int, dict[str, Any]]:
    """Return ``{issue_number: {labels, coordination_label, requirements, dependencies}}``.

    Only open, non-pull-request issues carrying a recognized coordination
    label are managed issues; the excluded status issue is never one even if
    mislabeled.
    """
    managed: dict[int, dict[str, Any]] = {}
    for issue in open_issues:
        number = issue.get("number")
        if number is None or number == status_issue_number:
            continue
        if issue.get("pull_request"):
            continue
        labels = set(issue.get("labels") or [])
        coordination_labels = labels & COORDINATION_LABELS
        if not coordination_labels:
            continue
        # Malformed state (more than one coordination label) still admits
        # the issue to the graph so cycle/overlap detection can see it,
        # deterministically picking one label for reporting purposes.
        coordination_label = min(coordination_labels)
        scope = parse_scope(issue.get("body"))
        managed[number] = {
            "labels": labels,
            "coordination_label": coordination_label,
            "requirements": set(scope["requirements"]),
            "dependencies": list(scope["dependencies"]),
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


def failing_requirement_ids(evidence_report: dict[str, Any]) -> set[str]:
    """Return the failing requirement IDs of a *complete* evidence report.

    docs/architecture.md, "Repository-owned coordinator and Fullsend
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


def _find_repair_issue(
    managed: dict[int, dict[str, Any]],
) -> tuple[int, dict[str, Any]] | None:
    candidates = sorted(
        number for number, info in managed.items() if REPAIR_LABEL in info["labels"]
    )
    if not candidates:
        return None
    return candidates[0], managed[candidates[0]]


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

    *skip_issues* excludes issue numbers this run's coordinator proposal
    already targets (any `managed_issue_proposals[].issue`/`source_issues[]`)
    from this admission pass entirely -- cycle detection, dispatch, and
    red-main folding alike -- so a same-run race between ordinary admission
    dispatch and a proposal-driven rewrite, relabel, or supersede of the same
    issue cannot happen. The post-script passes this set only when the
    proposal itself parses as JSON; an unparseable or absent proposal leaves
    it empty, so admission still runs to completion on its own.

    Returns ``{"evaluated_main_sha", "issue_mutations", "closure_candidates",
    "notes"}``. ``issue_mutations`` reuses `scripts/coordinator_mutations.py`'s
    `relabel_issue`/`create_issue`/`update_issue` op shapes, plus a new
    `admit_issue` op (``{"op": "admit_issue", "issue": N}``) the post-script
    applies by adding `assignment-active` and setting the coordination label
    to `ready-to-code`. ``closure_candidates`` reuses the same shape
    `scripts/coordinator_mutations.py`'s `build_plan` emits for `supersede`.
    """
    open_issues = snapshot.get("open_issues", [])
    open_pull_requests = snapshot.get("open_pull_requests", [])
    live_runs = snapshot.get("live_runs", [])
    evidence_report = snapshot.get("evidence_report", {})
    main_sha = snapshot.get("snapshot", {}).get("main_sha")

    managed = _managed_issues(open_issues, status_issue_number)

    mutations: list[dict[str, Any]] = []
    closure_candidates: list[dict[str, Any]] = []
    notes: list[str] = []

    skipped = sorted((skip_issues or set()) & managed.keys())
    for number in skipped:
        managed.pop(number, None)
    if skipped:
        notes.append(
            f"skipping {skipped}: already targeted by this run's coordinator proposal"
        )

    cyclic = find_dependency_cycles(managed)
    for number in sorted(cyclic):
        info = managed[number]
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

    failing_ids = failing_requirement_ids(evidence_report)
    repair_issue = _find_repair_issue(managed)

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
            settled = (
                check_settled_status({number}, open_pull_requests, live_runs) is None
            )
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
                if repair_issue is not None:
                    repair_number, _ = repair_issue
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
                    f"#{number}: paused, not yet settled; its requirement(s) stay "
                    "with it until it settles"
                )

        repair_target_ids = failing_ids - unsettled_ids
        if repair_target_ids:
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
                if (
                    repair_info["coordination_label"] == "queued"
                    and repair_info["requirements"] != repair_target_ids
                ):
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
                    and repair_info["coordination_label"] == "queued"
                    and effective_requirements
                ):
                    mutations.append({"op": "admit_issue", "issue": repair_number})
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
        candidates = sorted(
            number
            for number, info in managed.items()
            if info["coordination_label"] == "queued"
            and number not in cyclic
            and REPAIR_LABEL not in info["labels"]
        )
        for number in candidates:
            info = managed[number]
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
