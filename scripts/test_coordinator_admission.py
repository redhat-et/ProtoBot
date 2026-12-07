"""Tests for `scripts/coordinator_admission.py` (issue #370).

Exercises the deterministic admission wrapper that implements [Scoped
parallel admission and assignment
lifetime](../docs/architecture.md#scoped-parallel-admission-and-assignment-lifetime):
dependency-cycle detection, requirement-overlap-gated dispatch, and the
red-main serialized repair assignment lifecycle. Pure of any GitHub API
access, following the same pattern as
`scripts/test_coordinator_mutations.py`.
"""

from __future__ import annotations

import unittest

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
) -> dict:
    body_lines = []
    if requirements is not None or dependencies is not None:
        body_lines.append("Intent: x")
        body_lines.append("Requirements: " + ", ".join(requirements or []))
        deps = ", ".join(f"#{d}" for d in (dependencies or []))
        body_lines.append("Dependencies: " + (deps or "none"))
    return {
        "number": number,
        "title": f"issue {number}",
        "state": "open",
        "labels": labels,
        "pull_request": pull_request,
        "body": "\n".join(body_lines) if body_lines else "",
    }


def _snapshot(
    open_issues: list[dict] | None = None,
    open_pull_requests: list[dict] | None = None,
    live_runs: list[dict] | None = None,
    evidence_report: dict | None = None,
    main_sha: str = MAIN_SHA,
) -> dict:
    return {
        "snapshot": {"main_sha": main_sha, "status_issue_number": STATUS_ISSUE},
        "open_issues": open_issues or [],
        "open_pull_requests": open_pull_requests or [],
        "live_runs": live_runs or [],
        "evidence_report": evidence_report or {},
        "review_comments": [],
        "state_digest": "sha256:" + "b" * 64,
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
            [_issue(1, ["queued"], requirements=["REQ-A"], dependencies=[2])],
            STATUS_ISSUE,
        )
        self.assertEqual(managed[1]["requirements"], {"REQ-A"})
        self.assertEqual(managed[1]["dependencies"], [2])
        self.assertEqual(managed[1]["coordination_label"], "queued")


class DependencyCycleTests(unittest.TestCase):
    def test_no_dependencies_has_no_cycle(self) -> None:
        managed = admission._managed_issues(
            [_issue(1, ["queued"], requirements=["REQ-A"], dependencies=[])],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), set())

    def test_two_issue_mutual_dependency_is_a_cycle(self) -> None:
        managed = admission._managed_issues(
            [
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-B"], dependencies=[1]),
            ],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), {1, 2})

    def test_self_dependency_is_a_cycle(self) -> None:
        managed = admission._managed_issues(
            [_issue(1, ["queued"], requirements=["REQ-A"], dependencies=[1])],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), {1})

    def test_dependency_on_a_closed_or_unmanaged_issue_is_not_a_cycle(self) -> None:
        managed = admission._managed_issues(
            [_issue(1, ["queued"], requirements=["REQ-A"], dependencies=[999])],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), set())

    def test_three_issue_cycle_is_fully_detected(self) -> None:
        managed = admission._managed_issues(
            [
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-B"], dependencies=[3]),
                _issue(3, ["queued"], requirements=["REQ-C"], dependencies=[1]),
            ],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), {1, 2, 3})

    def test_linear_chain_has_no_cycle(self) -> None:
        managed = admission._managed_issues(
            [
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-B"], dependencies=[3]),
                _issue(3, ["queued"], requirements=["REQ-C"], dependencies=[]),
            ],
            STATUS_ISSUE,
        )
        self.assertEqual(admission.find_dependency_cycles(managed), set())


class FailingRequirementIdsTests(unittest.TestCase):
    def test_incomplete_report_yields_no_failures(self) -> None:
        report = {"status": "incomplete", "requirements": []}
        self.assertEqual(admission.failing_requirement_ids(report), set())

    def test_complete_report_returns_only_failing_ids(self) -> None:
        report = _complete_report({"REQ-A": "passing", "REQ-B": "failing"})
        self.assertEqual(admission.failing_requirement_ids(report), {"REQ-B"})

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
            open_issues=[_issue(1, ["queued"], requirements=["REQ-A"], dependencies=[])]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [{"op": "admit_issue", "issue": 1}])

    def test_two_disjoint_queued_issues_are_both_admitted(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[]),
                _issue(2, ["queued"], requirements=["REQ-B"], dependencies=[]),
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
                    requirements=["REQ-A"],
                    dependencies=[],
                ),
                _issue(2, ["queued"], requirements=["REQ-A"], dependencies=[]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])

    def test_overlap_within_the_same_batch_admits_only_the_first(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[]),
                _issue(2, ["queued"], requirements=["REQ-A"], dependencies=[]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [{"op": "admit_issue", "issue": 1}])

    def test_unfinished_dependency_blocks_dispatch(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-B"], dependencies=[]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        ops = {m["issue"] for m in plan["issue_mutations"]}
        self.assertNotIn(1, ops)
        self.assertIn(2, ops)

    def test_finished_dependency_not_in_open_issues_does_not_block(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[999])
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [{"op": "admit_issue", "issue": 1}])

    def test_needs_replan_issue_is_not_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["needs-replan"], requirements=["REQ-A"], dependencies=[])
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])

    def test_skip_issues_excludes_a_proposal_targeted_issue_from_dispatch(
        self,
    ) -> None:
        snapshot = _snapshot(
            open_issues=[_issue(1, ["queued"], requirements=["REQ-A"], dependencies=[])]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE, skip_issues={1})
        self.assertEqual(plan["issue_mutations"], [])
        self.assertTrue(any("skipping" in note for note in plan["notes"]))

    def test_skip_issues_excludes_from_cycle_detection_too(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-B"], dependencies=[1]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE, skip_issues={2})
        # #2 is gone from the graph, so #1's dependency on it is treated as
        # already finished and #1 is no longer part of a cycle.
        self.assertEqual(plan["issue_mutations"], [{"op": "admit_issue", "issue": 1}])


class DependencyCycleRelabelTests(unittest.TestCase):
    def test_cycle_members_are_relabeled_needs_replan(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[2]),
                _issue(2, ["queued"], requirements=["REQ-B"], dependencies=[1]),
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
                _issue(1, ["needs-replan"], requirements=["REQ-A"], dependencies=[2]),
                _issue(2, ["needs-replan"], requirements=["REQ-B"], dependencies=[1]),
            ]
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])


class RedMainRepairTests(unittest.TestCase):
    def test_green_main_does_not_create_a_repair_issue(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[])
            ],
            evidence_report=_complete_report({"REQ-A": "passing"}),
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
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[])
            ],
            evidence_report=_complete_report({"REQ-B": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        # Ordinary queued work is not dispatched while main is red.
        self.assertFalse(any(m.get("issue") == 1 for m in plan["issue_mutations"]))
        create_ops = [m for m in plan["issue_mutations"] if m["op"] == "create_issue"]
        self.assertEqual(len(create_ops), 1)
        self.assertIn(admission.REPAIR_LABEL, create_ops[0]["labels"])
        self.assertIn("REQ-B", create_ops[0]["body"])

    def test_incomplete_evidence_does_not_trigger_repair(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(1, ["queued"], requirements=["REQ-A"], dependencies=[])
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
                    requirements=["REQ-A"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-A": "failing"}),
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
                    requirements=["REQ-A"],
                    dependencies=[],
                ),
                _issue(2, [admission.REPAIR_LABEL, "queued"], requirements=[]),
            ],
            open_pull_requests=[{"head": "agent/1-repair-attempt"}],
            evidence_report=_complete_report({"REQ-A": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        # REQ-A stays uncovered (with #1) rather than being folded into #2.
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
                    requirements=["REQ-A"],
                    dependencies=[],
                ),
                _issue(2, [admission.REPAIR_LABEL, "queued"], requirements=[]),
            ],
            evidence_report=_complete_report({"REQ-A": "failing"}),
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
                        "requirement(s) ['REQ-A'] and is settled (no live run "
                        "or open pull request)."
                    ),
                    "reviewer_links": [],
                }
            ],
        )
        # REQ-A now belongs in the repair issue's scope.
        update_ops = [m for m in plan["issue_mutations"] if m["op"] == "update_issue"]
        self.assertEqual(len(update_ops), 1)
        self.assertIn("REQ-A", update_ops[0]["body"])

    def test_existing_queued_repair_issue_is_dispatched(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    [admission.REPAIR_LABEL, "queued"],
                    requirements=["REQ-A"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-A": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertIn({"op": "admit_issue", "issue": 1}, plan["issue_mutations"])

    def test_active_repair_issue_scope_is_not_rewritten(self) -> None:
        snapshot = _snapshot(
            open_issues=[
                _issue(
                    1,
                    [admission.REPAIR_LABEL, "assignment-active", "ready-to-code"],
                    requirements=["REQ-A"],
                    dependencies=[],
                )
            ],
            evidence_report=_complete_report({"REQ-A": "failing", "REQ-B": "failing"}),
        )
        plan = admission.build_admission_plan(snapshot, STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])


if __name__ == "__main__":
    unittest.main()
