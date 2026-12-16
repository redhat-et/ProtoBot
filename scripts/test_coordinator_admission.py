"""Tests for `scripts/coordinator_admission.py` (issue #370).

Exercises the deterministic admission wrapper that implements [Scoped
parallel admission and assignment
lifetime](../Architecture.md#scoped-parallel-admission-and-assignment-lifetime):
dependency-cycle detection, requirement-overlap-gated dispatch, and the
red-main serialized repair assignment lifecycle. Pure of any GitHub API
access, following the same pattern as
`scripts/test_coordinator_mutations.py`.
"""

from __future__ import annotations

import unittest
from pathlib import Path

if __package__:
    from scripts import coordinator_admission as admission
else:
    import coordinator_admission as admission

STATUS_ISSUE = 705
MAIN_SHA = "a" * 40


def _issue(
    number: int,
    labels: list[str],
    requirements: list[str] | None = None,
    dependencies: list[int] | None = None,
    pull_request: bool = False,
    body: str | None = None,
) -> dict:
    body_lines = []
    if requirements is not None or dependencies is not None:
        body_lines.append("Intent: x")
        body_lines.append("Requirements: " + ", ".join(requirements or []))
        deps = ", ".join(f"#{d}" for d in (dependencies or []))
        body_lines.append("Dependencies: " + (deps or "none"))
    if body is not None:
        rendered = body
    else:
        rendered = "\n".join(body_lines) if body_lines else ""
    return {
        "number": number,
        "title": f"issue {number}",
        "state": "open",
        "labels": labels,
        "pull_request": pull_request,
        "body": rendered,
    }


def _repair_issue(
    number: int,
    labels: list[str],
    requirements: list[str] | None = None,
) -> dict:
    """Build a repair-labeled issue body as the admission wrapper renders it."""
    issue = _issue(
        number,
        labels,
        requirements=requirements,
        dependencies=[] if requirements is not None else None,
    )
    marker = (
        f"\n{admission.REPAIR_ADMISSION_MARKER}"
        if issue["body"]
        else admission.REPAIR_ADMISSION_MARKER
    )
    issue["body"] = f"{issue['body']}{marker}\n"
    return issue


def _snapshot(
    open_issues: list[dict] | None = None,
    open_pull_requests: list[dict] | None = None,
    live_runs: list[dict] | None = None,
    evidence_report: dict | None = None,
    main_sha: str = MAIN_SHA,
    source_ask_inventory: object = None,
) -> dict:
    return {
        "snapshot": {"main_sha": main_sha, "status_issue_number": STATUS_ISSUE},
        "open_issues": open_issues or [],
        "open_pull_requests": open_pull_requests or [],
        "live_runs": live_runs or [],
        "evidence_report": evidence_report or {},
        "review_comments": [],
        "state_digest": "sha256:" + "b" * 64,
        "source_ask_inventory": source_ask_inventory,
    }


def _complete_report(statuses: dict[str, str]) -> dict:
    return {
        "schema_version": 1,
        "status": "complete",
        "requirements": [
            {"requirement_id": req, "status": status}
            for req, status in statuses.items()
        ],
    }


class ManagedIssuesTests(unittest.TestCase):
    def test_pull_requests_are_excluded(self) -> None:
        managed = admission._managed_issues(
            [_issue(1, ["queued"], pull_request=True)], STATUS_ISSUE
        )
        self.assertEqual(managed, {})

    def test_status_issue_is_excluded_even_if_labeled(self) -> None:
        managed = admission._managed_issues(
            [_issue(STATUS_ISSUE, ["queued"])], STATUS_ISSUE
        )
        self.assertEqual(managed, {})

    def test_issue_without_a_coordination_label_is_ignored(self) -> None:
        managed = admission._managed_issues([_issue(1, ["bug"])], STATUS_ISSUE)
        self.assertEqual(managed, {})

    def test_parses_requirements_and_dependencies_from_body(self) -> None:
        managed = admission._managed_issues(
            [_issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[2])],
            STATUS_ISSUE,
        )
        self.assertEqual(managed[1]["requirements"], {"REQ-AAA-00001"})
        self.assertEqual(managed[1]["dependencies"], [2])
        self.assertEqual(managed[1]["coordination_label"], "queued")
        self.assertFalse(managed[1]["is_torn"])
        self.assertEqual(managed[1]["torn_labels"], [])

    def test_torn_coordination_labels_yield_no_scalar_coordination_label(
        self,
    ) -> None:
        """Issue #1026: a scalar ``min()`` pick left scalar-equality checks
        free to treat a torn issue as validly in whichever state the pick
        landed on. ``coordination_label`` must be ``None`` whenever more
        than one coordination label is present, regardless of which labels
        they are or their alphabetical order.
        """
        managed = admission._managed_issues(
            [
                _issue(
                    1,
                    ["queued", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            STATUS_ISSUE,
        )
        self.assertIsNone(managed[1]["coordination_label"])
        self.assertTrue(managed[1]["is_torn"])
        self.assertEqual(managed[1]["torn_labels"], ["queued", "ready-to-code"])


class DependencyCycleTests(unittest.TestCase):
    def test_no_dependencies_has_no_cycle(self) -> None:
        managed = admission._managed_issues(
            [_issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[])],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), set())

    def test_two_issue_mutual_dependency_is_a_cycle(self) -> None:
        managed = admission._managed_issues(
            [
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-BBB-00001"], dependencies=[1]),
            ],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), {1, 2})

    def test_self_dependency_is_a_cycle(self) -> None:
        managed = admission._managed_issues(
            [_issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[1])],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), {1})

    def test_dependency_on_a_closed_or_unmanaged_issue_is_not_a_cycle(self) -> None:
        managed = admission._managed_issues(
            [_issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[999])],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), set())

    def test_three_issue_cycle_is_fully_detected(self) -> None:
        managed = admission._managed_issues(
            [
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-BBB-00001"], dependencies=[3]),
                _issue(3, ["queued"], requirements=["REQ-CCC-00001"], dependencies=[1]),
            ],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), {1, 2, 3})

    def test_linear_chain_has_no_cycle(self) -> None:
        managed = admission._managed_issues(
            [
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-BBB-00001"], dependencies=[3]),
                _issue(3, ["queued"], requirements=["REQ-CCC-00001"], dependencies=[]),
            ],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), set())


class FailingRequirementIdsTests(unittest.TestCase):
    def test_incomplete_report_yields_no_failures(self) -> None:
        report = {"status": "incomplete", "requirements": []}
        self.assertEqual(admission.failing_requirement_ids(report), set())

    def test_complete_report_returns_only_failing_ids(self) -> None:
        report = _complete_report(
            {"REQ-AAA-00001": "passing", "REQ-BBB-00001": "failing"}
        )
        self.assertEqual(admission.failing_requirement_ids(report), {"REQ-BBB-00001"})

    def test_empty_report_yields_no_failures(self) -> None:
        self.assertEqual(admission.failing_requirement_ids({}), set())


class BuildAdmissionPlanDispatchTests(unittest.TestCase):
    def test_empty_snapshot_dispatches_nothing(self) -> None:
        plan = admission.build_admission_plan(_snapshot(), STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])
        self.assertEqual(plan["closure_candidates"], [])
        self.assertEqual(plan["evaluated_main_sha"], MAIN_SHA)

    def test_queued_issue_with_no_conflict_is_admitted(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[])
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [{"op": "admit_issue", "issue": 1}])

    def test_two_disjoint_queued_issues_are_both_admitted(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[]),
                _issue(2, ["queued"], requirements=["REQ-BBB-00001"], dependencies=[]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        ops = [m["issue"] for m in plan["issue_mutations"]]
        self.assertEqual(sorted(ops), [1, 2])

    def test_overlap_with_active_assignment_blocks_dispatch(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                ),
                _issue(2, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])

    def test_overlap_within_the_same_batch_admits_only_the_first(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[]),
                _issue(2, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [{"op": "admit_issue", "issue": 1}])

    def test_unfinished_dependency_blocks_dispatch(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-BBB-00001"], dependencies=[]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        ops = {m["issue"] for m in plan["issue_mutations"]}
        self.assertNotIn(1, ops)
        self.assertIn(2, ops)

    def test_finished_dependency_not_in_open_issues_does_not_block(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[999]
                )
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [{"op": "admit_issue", "issue": 1}])

    def test_needs_replan_issue_is_not_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1, ["needs-replan"], requirements=["REQ-AAA-00001"], dependencies=[]
                )
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])

    def test_torn_labels_queued_and_superseded_is_not_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["queued", "superseded"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])
        self.assertIn(
            "#1: not dispatched: torn coordination labels (['queued', 'superseded']); "
            "needs human or coordinator review",
            plan["notes"],
        )

    def test_torn_labels_queued_and_needs_replan_is_not_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["queued", "needs-replan"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])
        self.assertIn(
            "#1: not dispatched: torn coordination labels (['needs-replan', 'queued']); "
            "needs human or coordinator review",
            plan["notes"],
        )

    def test_torn_labels_queued_and_ready_to_code_is_not_dispatched(self) -> None:
        """Issue #1026: alphabetical min() previously resolved this torn
        pair to ``coordination_label == "queued"`` with no ad-hoc exclusion
        catching it (the ad-hoc check only intersected ``{needs-replan,
        superseded}``), so admission dispatched it despite the torn state.
        """
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["queued", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])
        self.assertIn(
            "#1: not dispatched: torn coordination labels (['queued', 'ready-to-code']); "
            "needs human or coordinator review",
            plan["notes"],
        )

    def test_skip_issues_excludes_a_proposal_targeted_issue_from_dispatch(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[])
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE, skip_issues={1})
        self.assertEqual(plan["issue_mutations"], [])
        self.assertTrue(any("skipping" in note for note in plan["notes"]))

    def test_skip_issues_are_kept_in_the_graph_for_cycle_and_dependency_checks(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-BBB-00001"], dependencies=[1]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE, skip_issues={2})
        # #2 stays in the graph: the cycle is still detected, #1 is not
        # admitted, and only #2's own relabel is suppressed.
        relabels = {
            m["issue"]: m for m in plan["issue_mutations"] if m["op"] == "relabel_issue"
        }
        self.assertEqual(set(relabels), {1})
        self.assertEqual(relabels[1]["set_coordination_label"], "needs-replan")
        self.assertFalse(any(m["op"] == "admit_issue" for m in plan["issue_mutations"]))
        self.assertTrue(any("skipping" in note for note in plan["notes"]))

    def test_skipped_open_dependency_blocks_dispatch(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-BBB-00001"], dependencies=[]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE, skip_issues={2})
        # #2 is targeted by this run's proposal, not finished; #1's
        # dependency on the open #2 is unresolved, so #1 is not admitted.
        self.assertEqual(plan["issue_mutations"], [])
        self.assertTrue(any("dependency-blocked" in note for note in plan["notes"]))


class DependencyCycleRelabelTests(unittest.TestCase):
    def test_cycle_members_are_relabeled_needs_replan(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-BBB-00001"], dependencies=[1]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        relabels = {
            m["issue"]: m for m in plan["issue_mutations"] if m["op"] == "relabel_issue"
        }
        self.assertEqual(set(relabels), {1, 2})
        for mutation in relabels.values():
            self.assertEqual(mutation["set_coordination_label"], "needs-replan")
        # Cyclic issues are not also dispatched.
        self.assertFalse(any(m["op"] == "admit_issue" for m in plan["issue_mutations"]))

    def test_already_needs_replan_cycle_member_is_not_relabeled_again(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["needs-replan"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[2],
                ),
                _issue(
                    2,
                    ["needs-replan"],
                    requirements=["REQ-BBB-00001"],
                    dependencies=[1],
                ),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])


class RedMainRepairTests(unittest.TestCase):
    def test_green_main_does_not_create_a_repair_issue(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[])
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(m == {"op": "admit_issue", "issue": 1} for m in plan["issue_mutations"])
        )

    def test_failing_evidence_halts_ordinary_dispatch_and_creates_repair_issue(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[])
            ],
            evidence_report=_complete_report({"REQ-BBB-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        # Ordinary queued work is not dispatched while main is red.
        self.assertFalse(any(m.get("issue") == 1 for m in plan["issue_mutations"]))
        create_ops = [m for m in plan["issue_mutations"] if m["op"] == "create_issue"]
        self.assertEqual(len(create_ops), 1)
        self.assertIn(admission.REPAIR_LABEL, create_ops[0]["labels"])
        self.assertIn("REQ-BBB-00001", create_ops[0]["body"])

    def test_incomplete_evidence_does_not_trigger_repair(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[])
            ],
            evidence_report={"status": "incomplete", "requirements": []},
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [{"op": "admit_issue", "issue": 1}])

    def test_active_assignment_holding_failing_requirement_is_paused(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        relabels = [m for m in plan["issue_mutations"] if m["op"] == "relabel_issue"]
        self.assertEqual(len(relabels), 1)
        self.assertEqual(relabels[0]["issue"], 1)
        self.assertEqual(relabels[0]["set_coordination_label"], "needs-replan")

    def test_paused_assignment_still_unsettled_is_not_folded_into_repair(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                ),
                _repair_issue(2, [admission.REPAIR_LABEL, "queued"], requirements=[]),
            ],
            open_pull_requests=[{"head": "agent/1-repair-attempt"}],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        # REQ-AAA-00001 stays uncovered (with #1) rather than being folded into #2.
        update_ops = [m for m in plan["issue_mutations"] if m["op"] == "update_issue"]
        self.assertEqual(update_ops, [])

    def test_settled_paused_assignment_is_folded_into_existing_repair_issue(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "needs-replan"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                ),
                _repair_issue(2, [admission.REPAIR_LABEL, "queued"], requirements=[]),
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(
            plan["closure_candidates"],
            [
                {
                    "issue": 1,
                    "reason": "repair-fold",
                    "replacement_issues": [2],
                    "rationale": (
                        "Folded into red-main repair issue #2: holds failing "
                        "requirement(s) ['REQ-AAA-00001'] and is settled (no live run "
                        "or open pull request)."
                    ),
                    "reviewer_links": [],
                }
            ],
        )
        # REQ-AAA-00001 now belongs in the repair issue's scope.
        update_ops = [m for m in plan["issue_mutations"] if m["op"] == "update_issue"]
        self.assertEqual(len(update_ops), 1)
        self.assertIn("REQ-AAA-00001", update_ops[0]["body"])

    def test_torn_labels_repair_does_not_fold_settled_assignment(self) -> None:
        """Issue #1187: PR #1102 widened the torn-repair block to cover
        every torn coordination-label pair, but the settled-fold branch
        above it still folded unconditionally. A settled assignment holding
        a failing requirement must not be folded into a torn repair issue --
        the requirement would then join neither the repair issue's scope
        nor the original (now-closed) assignment.
        """
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "needs-replan"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                ),
                _repair_issue(
                    2,
                    [admission.REPAIR_LABEL, "queued", "ready-to-code"],
                    requirements=[],
                ),
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertFalse(
            any(
                c["issue"] == 1 and c["reason"] == "repair-fold"
                for c in plan["closure_candidates"]
            )
        )
        self.assertIn(
            "#1: settled but not folded into repair issue #2: torn "
            "coordination labels (['queued', 'ready-to-code']); needs human "
            "or coordinator review",
            plan["notes"],
        )
        # Scope is not updated into the torn repair issue either.
        update_ops = [m for m in plan["issue_mutations"] if m["op"] == "update_issue"]
        self.assertEqual(update_ops, [])

    def test_missing_snapshots_defer_repair_fold(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                ),
                _repair_issue(2, [admission.REPAIR_LABEL, "queued"], requirements=[]),
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        snapshot["open_pull_requests"] = None
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any("paused, not yet settled" in note for note in plan["notes"])
        )

    def test_existing_queued_repair_issue_is_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _repair_issue(
                    1,
                    [admission.REPAIR_LABEL, "queued"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertIn({"op": "admit_issue", "issue": 1}, plan["issue_mutations"])

    def test_torn_labels_repair_queued_and_superseded_is_not_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _repair_issue(
                    1,
                    [admission.REPAIR_LABEL, "queued", "superseded"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertFalse(any(m["op"] == "admit_issue" for m in plan["issue_mutations"]))
        self.assertIn(
            "repair issue #1: not dispatched: torn coordination labels "
            "(['queued', 'superseded']); needs human or coordinator review",
            plan["notes"],
        )

    def test_torn_labels_repair_queued_and_needs_replan_is_not_dispatched(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _repair_issue(
                    1,
                    [admission.REPAIR_LABEL, "queued", "needs-replan"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertFalse(any(m["op"] == "admit_issue" for m in plan["issue_mutations"]))
        self.assertIn(
            "repair issue #1: not dispatched: torn coordination labels "
            "(['needs-replan', 'queued']); needs human or coordinator review",
            plan["notes"],
        )

    def test_torn_labels_repair_queued_and_ready_to_code_is_not_dispatched(
        self,
    ) -> None:
        """Issue #1026: the ad-hoc ``labels & {needs-replan, superseded}``
        check never caught this pair -- ``is_torn`` does, regardless of
        which coordination labels are involved.
        """
        snapshot = _snapshot(
            open_issues=[
                _repair_issue(
                    1,
                    [admission.REPAIR_LABEL, "queued", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertFalse(any(m["op"] == "admit_issue" for m in plan["issue_mutations"]))
        self.assertIn(
            "repair issue #1: not dispatched: torn coordination labels "
            "(['queued', 'ready-to-code']); needs human or coordinator review",
            plan["notes"],
        )

    def test_torn_labels_repair_scope_is_not_updated(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _repair_issue(
                    1,
                    [admission.REPAIR_LABEL, "queued", "superseded"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            evidence_report=_complete_report({"REQ-BBB-00002": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertFalse(
            any(m["op"] == "update_issue" for m in plan["issue_mutations"])
        )
        self.assertIn(
            "repair issue #1: not updating scope: torn coordination labels "
            "(['queued', 'superseded']); needs human or coordinator review",
            plan["notes"],
        )

    def test_active_repair_issue_scope_is_not_rewritten(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _repair_issue(
                    1,
                    [admission.REPAIR_LABEL, "assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            evidence_report=_complete_report(
                {"REQ-AAA-00001": "failing", "REQ-BBB-00001": "failing"}
            ),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])


class ScopeFailClosedTests(unittest.TestCase):
    def test_missing_requirements_line_is_not_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], body="Intent: x\nRequirements REQ-AAA-00001\n")
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])
        self.assertTrue(any("no valid scope" in note for note in plan["notes"]))

    def test_bodyless_issue_is_not_dispatched(self) -> None:
        issue = _issue(1, ["queued"])
        issue.pop("body")
        plan = admission.build_admission_plan(
            _snapshot(open_issues=[issue]), STATUS_ISSUE
        )
        self.assertEqual(plan["issue_mutations"], [])
        self.assertTrue(any("no valid scope" in note for note in plan["notes"]))

    def test_requirement_id_outside_the_pattern_is_not_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["bogus-id"], dependencies=[])
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])

    def test_injection_shaped_requirement_stays_data_and_is_not_dispatched(
        self,
    ) -> None:
        opencode_pwned = Path("/tmp/opencode/PWNED846")
        opencode_pwned.unlink(missing_ok=True)
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["queued"],
                    body="Intent: x\nRequirements: REQ-A; touch /tmp/opencode/PWNED846\n",
                )
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])
        self.assertFalse(opencode_pwned.exists())

    def test_unparseable_scope_issue_still_blocks_its_dependents(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], body="no scope lines here"),
                _issue(2, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[1]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])
        self.assertTrue(any("dependency-blocked" in note for note in plan["notes"]))


class LabelOnlyActiveTests(unittest.TestCase):
    def test_active_assignment_without_a_coordination_label_claims_its_requirement(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                ),
                _issue(2, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])
        self.assertTrue(any("already held" in note for note in plan["notes"]))

    def test_active_assignment_with_no_coordination_label_is_paused_in_red_main(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        relabels = [m for m in plan["issue_mutations"] if m["op"] == "relabel_issue"]
        self.assertEqual(len(relabels), 1)
        self.assertEqual(relabels[0]["issue"], 1)
        self.assertEqual(relabels[0]["set_coordination_label"], "needs-replan")

    def test_active_assignment_with_no_coordination_label_and_no_scope_fails_closed(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["assignment-active"]),  # no body at all
                _issue(2, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        # Nothing is dispatched while the active assignment's scope is
        # unverifiable, and the unverifiable assignment is paused.
        self.assertFalse(any(m["op"] == "admit_issue" for m in plan["issue_mutations"]))
        relabels = [m for m in plan["issue_mutations"] if m["op"] == "relabel_issue"]
        self.assertEqual(len(relabels), 1)
        self.assertEqual(relabels[0]["issue"], 1)
        self.assertEqual(relabels[0]["set_coordination_label"], "needs-replan")
        self.assertTrue(any("failing closed" in note for note in plan["notes"]))


class SkippedActiveInRedMainTests(unittest.TestCase):
    def test_skipped_active_assignment_holding_a_failing_requirement_is_paused(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE, skip_issues={1})
        relabels = [m for m in plan["issue_mutations"] if m["op"] == "relabel_issue"]
        self.assertEqual(len(relabels), 1)
        self.assertEqual(relabels[0]["issue"], 1)
        self.assertEqual(relabels[0]["set_coordination_label"], "needs-replan")

    def test_skipped_active_assignment_is_not_folded_into_a_repair_issue(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "needs-replan"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                ),
                _repair_issue(2, [admission.REPAIR_LABEL, "queued"], requirements=[]),
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE, skip_issues={1})
        self.assertEqual(plan["closure_candidates"], [])


class RepairIssueMarkerTests(unittest.TestCase):
    def test_repair_labeled_issue_without_the_admission_marker_is_not_rewritten(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(9, ["repair-assignment", "queued"], requirements=[]),
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        targeted = [m for m in plan["issue_mutations"] if m.get("issue") == 9]
        self.assertEqual(targeted, [])
        # A fresh, properly marked repair issue is created instead.
        create_ops = [m for m in plan["issue_mutations"] if m["op"] == "create_issue"]
        self.assertEqual(len(create_ops), 1)
        self.assertTrue(
            any("conflict" in note and "#9" in note for note in plan["notes"])
        )

    def test_repair_labeled_issue_without_the_marker_is_not_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    9,
                    ["repair-assignment", "queued"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                ),
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertFalse(any(m["op"] == "admit_issue" for m in plan["issue_mutations"]))

    def test_marked_repair_issue_is_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _repair_issue(
                    9,
                    ["repair-assignment", "queued"],
                    requirements=["REQ-AAA-00001"],
                ),
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertIn({"op": "admit_issue", "issue": 9}, plan["issue_mutations"])

    def test_skipped_repair_issue_is_not_rewritten_or_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _repair_issue(
                    9,
                    ["repair-assignment", "queued"],
                    requirements=["REQ-BBB-00001"],
                ),
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE, skip_issues={9})
        targeted = [m for m in plan["issue_mutations"] if m.get("issue") == 9]
        self.assertEqual(targeted, [])


class StaleRepairIssueTests(unittest.TestCase):
    def test_green_main_reports_a_stale_repair_issue_and_does_not_close_it(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _repair_issue(
                    9,
                    ["repair-assignment", "queued"],
                    requirements=["REQ-AAA-00001"],
                ),
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        # Not dispatched on green main (repair issues never dispatch there),
        # not closed, and reported as stale.
        self.assertEqual(plan["issue_mutations"], [])
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any("stale" in note or "repair issue #9" in note for note in plan["notes"])
        )


class CompletionClosureTests(unittest.TestCase):
    def test_active_assignment_with_all_requirements_passing_is_closed(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001", "REQ-AAA-00002"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report(
                {"REQ-AAA-00001": "passing", "REQ-AAA-00002": "passing"}
            ),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(
            plan["closure_candidates"],
            [
                {
                    "issue": 1,
                    "reason": "completion",
                    "replacement_issues": [],
                    "rationale": (
                        "Evidence-driven completion: every scoped requirement "
                        "['REQ-AAA-00001', 'REQ-AAA-00002'] has adequate tests "
                        "that execute and pass in the latest main evidence report."
                    ),
                    "reviewer_links": [],
                }
            ],
        )

    def test_partially_passing_active_assignment_is_not_closed(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001", "REQ-AAA-00002"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report(
                {"REQ-AAA-00001": "passing", "REQ-AAA-00002": "untested"}
            ),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_missing_requirement_entry_in_evidence_report_is_not_closed(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001", "REQ-AAA-00002"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_incomplete_evidence_never_closes_a_passing_assignment(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report={
                "status": "incomplete",
                "requirements": [
                    {"requirement_id": "REQ-AAA-00001", "status": "passing"}
                ],
            },
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_queued_issue_is_never_a_completion_candidate(self) -> None:
        # A queued issue is ordinary dispatch work regardless of what its
        # scoped requirement IDs currently show -- it has not been worked
        # yet, so coincidentally-passing evidence does not complete it.
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-AAA-00001"], dependencies=[])
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertIn({"op": "admit_issue", "issue": 1}, plan["issue_mutations"])

    def test_needs_replan_active_assignment_is_not_closed(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "needs-replan"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_superseded_active_assignment_is_not_closed(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "superseded"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_torn_labels_active_ready_to_code_and_superseded_is_not_closed(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code", "superseded"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_torn_labels_active_queued_and_superseded_is_not_closed(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "queued", "superseded"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_repair_issue_is_never_a_completion_candidate(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _repair_issue(
                    9,
                    [admission.REPAIR_LABEL, "assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_unsettled_passing_assignment_is_deferred_not_closed(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            open_pull_requests=[{"head": {"ref": "agent/1-finish-it"}}],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any("deferring completion closure" in note for note in plan["notes"])
        )

    def test_skipped_passing_assignment_is_not_closed(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE, skip_issues={1})
        self.assertEqual(plan["closure_candidates"], [])

    def test_unparseable_scope_active_assignment_is_not_closed(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["assignment-active", "ready-to-code"], body="no scope here")
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_cyclic_active_assignments_are_not_closed(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[2],
                ),
                _issue(
                    2,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-BBB-00001"],
                    dependencies=[1],
                ),
            ],
            evidence_report=_complete_report(
                {"REQ-AAA-00001": "passing", "REQ-BBB-00001": "passing"}
            ),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        relabels = {
            m["issue"]: m for m in plan["issue_mutations"] if m["op"] == "relabel_issue"
        }
        self.assertEqual(set(relabels), {1, 2})

    def test_active_assignment_without_a_coordination_label_is_closed(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(
            plan["closure_candidates"],
            [
                {
                    "issue": 1,
                    "reason": "completion",
                    "replacement_issues": [],
                    "rationale": (
                        "Evidence-driven completion: every scoped requirement "
                        "['REQ-AAA-00001'] has adequate tests that execute and pass "
                        "in the latest main evidence report."
                    ),
                    "reviewer_links": [],
                }
            ],
        )

    def test_missing_open_pull_requests_snapshot_defers_completion_closure(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        snapshot["open_pull_requests"] = None
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any(
                "deferring completion closure" in note
                and "missing or unreadable" in note
                for note in plan["notes"]
            )
        )

    def test_missing_live_runs_snapshot_defers_completion_closure(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        snapshot["live_runs"] = None
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any(
                "deferring completion closure" in note
                and "missing or unreadable" in note
                for note in plan["notes"]
            )
        )

    def test_active_assignment_closes_when_scope_passes_even_if_another_issue_fails(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                ),
                _issue(
                    2,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-BBB-00001"],
                    dependencies=[],
                ),
            ],
            evidence_report=_complete_report(
                {"REQ-AAA-00001": "passing", "REQ-BBB-00001": "failing"}
            ),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(
            [c["issue"] for c in plan["closure_candidates"]],
            [1],
        )
        self.assertEqual(plan["closure_candidates"][0]["reason"], "completion")

    def test_completion_closure_populates_reviewer_links_when_present(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        snapshot["review_comments"] = [
            {
                "html_url": "https://github.com/example/repo/pull/1#issuecomment-123",
                "body": "Reviewed: closes the gap for #1, adequate coverage confirmed.",
            }
        ]
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(len(plan["closure_candidates"]), 1)
        self.assertEqual(
            plan["closure_candidates"][0]["reviewer_links"],
            ["https://github.com/example/repo/pull/1#issuecomment-123"],
        )


def _requirements_ask(
    source_issue: int,
    ask_id: str,
    requirement_ids: list[str],
    verified: bool,
    pull_request: int = 34,
) -> dict:
    return {
        "kind": "requirements",
        "source_issue": source_issue,
        "pull_request": pull_request,
        "ask_id": ask_id,
        "ask_text": f"ask {ask_id}",
        "requirements": requirement_ids,
        "verified": verified,
        "reason": "" if verified else "requirement(s) not passing",
    }


def _exclusion_ask(
    source_issue: int,
    ask_id: str,
    verified: bool,
    pull_request: int = 34,
) -> dict:
    return {
        "kind": "exclusion",
        "source_issue": source_issue,
        "pull_request": pull_request,
        "ask_id": ask_id,
        "ask_text": f"ask {ask_id}",
        "link": "https://github.com/example/repo/pull/34#issuecomment-1",
        "verified": verified,
        "reason": "" if verified else "linked review or comment could not be fetched",
    }


class SourceIssueClosureTests(unittest.TestCase):
    def test_verified_requirement_ask_yields_a_source_completion_candidate(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True)
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        candidates = plan["closure_candidates"]
        self.assertEqual([c["issue"] for c in candidates], [77])
        self.assertEqual(candidates[0]["reason"], "source-completion")
        self.assertEqual(candidates[0]["replacement_issues"], [])
        self.assertIn("REQ-AAA-00001", candidates[0]["rationale"])
        self.assertTrue(
            any("proposing source-completion closure" in note for note in plan["notes"])
        )

    def test_unverified_requirement_ask_keeps_the_source_issue_open(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=False)
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any(
                "source issue #77: keeping open" in note and "ASK-2" in note
                for note in plan["notes"]
            )
        )

    def test_unverified_exclusion_ask_keeps_the_source_issue_open(self) -> None:
        """A fully verified requirement side cannot mask an unverified exclusion."""
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True),
                _exclusion_ask(77, "ASK-3", verified=False),
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any("ASK-3" in note and "keeping open" in note for note in plan["notes"])
        )

    def test_verified_exclusion_and_requirement_asks_yield_a_candidate(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True),
                _exclusion_ask(77, "ASK-3", verified=True),
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual([c["issue"] for c in plan["closure_candidates"]], [77])
        rationale = plan["closure_candidates"][0]["rationale"]
        self.assertIn("requirement-mapped", rationale)
        self.assertIn("exclusion-mapped", rationale)

    def test_missing_inventory_fails_closed(self) -> None:
        snapshot = _snapshot(open_issues=[_issue(77, [])])
        del snapshot["source_ask_inventory"]
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any(
                "source-ask inventory not staged" in note and "fail closed" in note
                for note in plan["notes"]
            )
        )

    def test_unreadable_inventory_fails_closed(self) -> None:
        snapshot = _snapshot(open_issues=[_issue(77, [])], source_ask_inventory=None)
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(any("fail closed" in note for note in plan["notes"]))

    def test_malformed_inventory_fails_closed(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])], source_ask_inventory={"not": "a list"}
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(any("inventory is malformed" in note for note in plan["notes"]))

    def test_also_managed_source_issue_is_not_source_closed(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, ["queued"], requirements=["REQ-AAA-00001"])],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True)
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any("also managed" in note and "#77" in note for note in plan["notes"])
        )

    def test_skip_issue_set_never_source_closes(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True)
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE, skip_issues={77})
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any("#77" in note and "proposal" in note for note in plan["notes"])
        )

    def test_open_pull_request_linked_to_the_source_issue_defers_closure(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            open_pull_requests=[{"number": 5, "head": {"ref": "agent/77-fix"}}],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True)
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any("deferring source-issue closure" in note for note in plan["notes"])
        )

    def test_live_run_linked_to_the_source_issue_defers_closure(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            live_runs=[{"id": 9, "head_branch": "agent/77-fix"}],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True)
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_closed_source_issue_is_ignored(self) -> None:
        snapshot = _snapshot(
            open_issues=[],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True)
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_pull_request_named_in_inventory_is_ignored(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [], pull_request=True)],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True)
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(any("pull request" in note for note in plan["notes"]))

    def test_status_issue_named_in_inventory_is_ignored(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(STATUS_ISSUE, [])],
            source_ask_inventory=[
                _requirements_ask(
                    STATUS_ISSUE, "ASK-2", ["REQ-AAA-00001"], verified=True
                )
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])

    def test_malformed_inventory_entries_disable_the_whole_pass(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True),
                {
                    "kind": "requirements",
                    "source_issue": None,
                    "ask_id": "ASK-9",
                    "verified": True,
                    "reason": "",
                },
                "not-a-dict",
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(
            any("malformed" in note and "fail closed" in note for note in plan["notes"])
        )

    def test_non_boolean_verified_flag_disables_the_whole_pass(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True),
                _requirements_ask(77, "ASK-9", ["REQ-AAA-00001"], verified=True)
                | {"verified": "yes"},
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(any("fail closed" in note for note in plan["notes"]))

    def test_reviewer_links_include_a_comment_naming_the_ask_id(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True)
            ],
        )
        snapshot["review_comments"] = [
            {
                "html_url": "https://github.com/example/repo/pull/34#issuecomment-9",
                "body": "Verified ASK-2 is implemented on main.",
                "pull_request_number": 34,
            },
            {
                "html_url": "https://github.com/example/repo/pull/42#issuecomment-9",
                "body": "Verified ASK-2 is implemented on main.",
                "pull_request_number": 42,
            },
            {
                "html_url": "https://github.com/example/repo/pull/34#issuecomment-10",
                "body": "Unrelated noise.",
                "pull_request_number": 34,
            },
        ]
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(
            plan["closure_candidates"][0]["reviewer_links"],
            ["https://github.com/example/repo/pull/34#issuecomment-9"],
        )

    def test_reviewer_links_include_the_verified_exclusion_approval_link(self) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[_exclusion_ask(77, "ASK-3", verified=True)],
        )
        # No inline review comments: the exclusion approval link from the
        # inventory must still ride along as closure evidence.
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(
            plan["closure_candidates"][0]["reviewer_links"],
            ["https://github.com/example/repo/pull/34#issuecomment-1"],
        )

    def test_reviewer_links_combine_issue_mentions_and_ask_ids_without_duplicates(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[
                _requirements_ask(77, "ASK-2", ["REQ-AAA-00001"], verified=True)
            ],
        )
        url = "https://github.com/example/repo/pull/42#issuecomment-9"
        snapshot["review_comments"] = [
            {"html_url": url, "body": "Both #77 and ASK-2 were reviewed here."},
        ]
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"][0]["reviewer_links"], [url])

    def test_exclusion_only_verified_issue_closes_with_exclusion_rationale(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(77, [])],
            source_ask_inventory=[_exclusion_ask(77, "ASK-3", verified=True)],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual([c["issue"] for c in plan["closure_candidates"]], [77])
        self.assertIn("exclusion-mapped", plan["closure_candidates"][0]["rationale"])


class PassingRequirementIdsTests(unittest.TestCase):
    def test_incomplete_report_yields_no_passing_ids(self) -> None:
        self.assertEqual(
            admission.passing_requirement_ids(
                {"status": "incomplete", "requirements": []}
            ),
            set(),
        )

    def test_complete_report_returns_only_passing_ids(self) -> None:
        report = _complete_report(
            {"REQ-AAA-00001": "passing", "REQ-AAA-00002": "failing"}
        )
        self.assertEqual(admission.passing_requirement_ids(report), {"REQ-AAA-00001"})

    def test_empty_report_yields_no_passing_ids(self) -> None:
        self.assertEqual(admission.passing_requirement_ids({}), set())


class InventoryGateTests(unittest.TestCase):
    """Adequacy-asserting closures are withheld by the ask inventory (#983)."""

    @staticmethod
    def _managed_active(number: int, requirement: str = "REQ-AAA-00001") -> dict:
        return _issue(
            number,
            ["assignment-active", "ready-to-code"],
            requirements=[requirement],
            dependencies=[],
        )

    def test_managed_completion_withheld_by_unverified_ask(self) -> None:
        snapshot = _snapshot(
            open_issues=[self._managed_active(50)],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
            source_ask_inventory=[
                _requirements_ask(50, "ASK-5", ["REQ-OTHER-00001"], verified=False)
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(any("withheld" in note for note in plan["notes"]))

    def test_managed_completion_allowed_when_ask_verified(self) -> None:
        snapshot = _snapshot(
            open_issues=[self._managed_active(50)],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
            source_ask_inventory=[
                _requirements_ask(50, "ASK-5", ["REQ-AAA-00001"], verified=True)
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        reasons = [c["reason"] for c in plan["closure_candidates"]]
        self.assertIn("completion", reasons)

    def test_completion_closure_unaffected_by_absent_inventory(self) -> None:
        snapshot = _snapshot(
            open_issues=[self._managed_active(50)],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        reasons = [c["reason"] for c in plan["closure_candidates"]]
        self.assertIn("completion", reasons)

    def test_malformed_inventory_withholds_completion_closure(self) -> None:
        for inventory in (
            [
                {
                    **_requirements_ask(50, "ASK-5", ["REQ-AAA-00001"], verified=True),
                    "kind": "bogus",
                }
            ],
            [
                {
                    **_requirements_ask(50, "ASK-5", ["REQ-AAA-00001"], verified=True),
                    "requirements": "REQ-AAA-00001",
                }
            ],
            [
                {
                    **_requirements_ask(50, "ASK-5", ["REQ-AAA-00001"], verified=True),
                    "requirements": [7],
                }
            ],
            ["not-a-dict"],
        ):
            with self.subTest(inventory=inventory):
                snapshot = _snapshot(
                    open_issues=[self._managed_active(50)],
                    evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
                    source_ask_inventory=inventory,
                )
                plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
                self.assertEqual(plan["closure_candidates"], [])
                self.assertTrue(any("fail closed" in note for note in plan["notes"]))

    def test_retirement_closure_passes_through_a_malformed_inventory(self) -> None:
        open_issues = [
            _issue(
                60,
                ["assignment-active", "needs-replan"],
                requirements=["REQ-AAA-00001"],
                dependencies=[],
            ),
            _repair_issue(61, [admission.REPAIR_LABEL, "queued"], requirements=[]),
        ]
        snapshot = _snapshot(
            open_issues=open_issues,
            evidence_report=_complete_report({"REQ-AAA-00001": "failing"}),
            source_ask_inventory=["not-a-dict"],
        )
        snapshot["open_pull_requests"] = []
        snapshot["live_runs"] = []
        # Red main: a settled, paused assignment folds into a repair issue.
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        reasons = [c["reason"] for c in plan["closure_candidates"]]
        self.assertIn("repair-fold", reasons)


class PullRequestAttributionTests(unittest.TestCase):
    """An inventory entry without a pull-request number is unattributable."""

    def test_ask_without_pull_request_withholds_completion_closure(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    50,
                    ["assignment-active", "ready-to-code"],
                    requirements=["REQ-AAA-00001"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-AAA-00001": "passing"}),
            source_ask_inventory=[
                _requirements_ask(50, "ASK-5", ["REQ-AAA-00001"], verified=True)
                | {"pull_request": None}
            ],
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertTrue(any("fail closed" in note for note in plan["notes"]))


if __name__ == "__main__":
    unittest.main()
