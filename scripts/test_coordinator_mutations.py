"""Tests for `scripts/coordinator_mutations.py` (issue #369).

Exercises the deterministic wrapper the trusted post-script
(`.fullsend/scripts/post-protobot-coordinator.sh`) uses to turn an
already-schema-valid coordinator proposal and the staged snapshot
(`.fullsend-coordinator-snapshot/`) into hard precondition errors or an
ordered mutation plan, pure of any GitHub API access.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import coordinator_mutations as mutations
else:
    import coordinator_mutations as mutations

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "coordinator_mutations.py"
STATUS_ISSUE = 705
MAIN_SHA = "a" * 40


def _valid_proposal(**overrides: object) -> dict:
    proposal = {
        "schema_version": 1,
        "evaluated_main_sha": MAIN_SHA,
        "partial": False,
        "partial_reason": None,
        "reviewer_routing": [],
        "gap_accounting": [],
        "managed_issue_proposals": [],
        "unresolved_items": [],
    }
    proposal.update(overrides)
    return proposal


def _snapshot(**overrides: object) -> dict:
    snapshot = {
        "snapshot": {"main_sha": MAIN_SHA, "status_issue_number": STATUS_ISSUE},
        "open_issues": [],
        "open_pull_requests": [],
        "live_runs": [],
        "evidence_report": {},
        "review_comments": [],
        "state_digest": "sha256:" + "b" * 64,
    }
    snapshot.update(overrides)
    return snapshot


class CheckPreconditionsTests(unittest.TestCase):
    def test_empty_proposal_has_no_errors(self) -> None:
        self.assertEqual(
            mutations.check_preconditions(_valid_proposal(), _snapshot(), STATUS_ISSUE),
            [],
        )

    def test_evaluated_sha_must_match_staged_snapshot(self) -> None:
        proposal = _valid_proposal(evaluated_main_sha="c" * 40)
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(any("evaluated_main_sha" in e for e in errors))

    def test_status_issue_mismatch_is_rejected(self) -> None:
        snapshot = _snapshot()
        snapshot["snapshot"]["status_issue_number"] = 999
        errors = mutations.check_preconditions(
            _valid_proposal(), snapshot, STATUS_ISSUE
        )
        self.assertTrue(any("status_issue" in e for e in errors))

    def test_relabel_targeting_status_issue_is_rejected(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "relabel",
                    "issue": STATUS_ISSUE,
                    "coordination_label": "needs-replan",
                    "rationale": "should never be allowed",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(any("excluded coordinator status issue" in e for e in errors))

    def test_reviewer_routing_link_to_status_issue_is_rejected(self) -> None:
        proposal = _valid_proposal(
            reviewer_routing=[
                {
                    "token": "review-intent-gap",
                    "pull_request": 1,
                    "review_comment_url": "https://example/1",
                    "source_issue_action": "link",
                    "linked_source_issue": STATUS_ISSUE,
                    "summary": "gap",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(any("excluded coordinator status issue" in e for e in errors))

    def test_duplicate_requirement_claim_is_rejected(self) -> None:
        entry = {
            "action": "create",
            "issue": None,
            "intent": "x",
            "requirements": ["REQ-API-00001"],
            "dependencies": [],
            "coordination_label": "queued",
            "evidence_links": [],
            "rationale": "r",
        }
        other = dict(entry, intent="y")
        proposal = _valid_proposal(managed_issue_proposals=[entry, other])
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(any("claimed by more than one" in e for e in errors))

    def test_update_requires_existing_open_issue(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "update",
                    "issue": 42,
                    "intent": "x",
                    "requirements": ["REQ-API-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(any("not an existing open issue" in e for e in errors))

    def test_update_requires_queued_label(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "update",
                    "issue": 42,
                    "intent": "x",
                    "requirements": ["REQ-API-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "t",
                    "state": "open",
                    "labels": [],
                    "pull_request": False,
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("'queued' coordination" in e for e in errors))

    def test_update_rejects_assignment_active_issue(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "update",
                    "issue": 42,
                    "intent": "x",
                    "requirements": ["REQ-API-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "t",
                    "state": "open",
                    "labels": ["queued", "assignment-active"],
                    "pull_request": False,
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("assignment-active" in e for e in errors))

    def test_update_rejects_issue_with_open_linked_pull_request(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "update",
                    "issue": 42,
                    "intent": "x",
                    "requirements": ["REQ-API-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "t",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
            open_pull_requests=[
                {
                    "number": 1,
                    "title": "p",
                    "state": "open",
                    "head": "agent/42-fix",
                    "base": "main",
                    "draft": False,
                }
            ],
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("eligible for a queued-only rewrite" in e for e in errors))

    def test_relabel_is_exempt_from_queued_only_rule(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "relabel",
                    "issue": 42,
                    "coordination_label": "needs-replan",
                    "rationale": "bad plan",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "t",
                    "state": "open",
                    "labels": ["assignment-active"],
                    "pull_request": False,
                }
            ],
            open_pull_requests=[
                {
                    "number": 1,
                    "title": "p",
                    "state": "open",
                    "head": "agent/42-fix",
                    "base": "main",
                    "draft": False,
                }
            ],
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_create_is_exempt_from_queued_only_rule(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
                    "requirements": ["REQ-API-00009"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE), []
        )


class BuildPlanTests(unittest.TestCase):
    def test_create_action_emits_create_issue_op(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "Cover REQ-API-00009",
                    "requirements": ["REQ-API-00009"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        plan = mutations.build_plan(proposal, _snapshot(), STATUS_ISSUE)
        self.assertEqual(len(plan["issue_mutations"]), 1)
        op = plan["issue_mutations"][0]
        self.assertEqual(op["op"], "create_issue")
        self.assertEqual(op["labels"], ["queued"])
        self.assertIn("REQ-API-00009", op["body"])

    def test_relabel_action_emits_relabel_and_comment(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "relabel",
                    "issue": 42,
                    "coordination_label": "needs-replan",
                    "rationale": "the plan is wrong",
                }
            ]
        )
        plan = mutations.build_plan(proposal, _snapshot(), STATUS_ISSUE)
        self.assertEqual(len(plan["issue_mutations"]), 1)
        op = plan["issue_mutations"][0]
        self.assertEqual(op["op"], "relabel_issue")
        self.assertEqual(op["set_coordination_label"], "needs-replan")
        self.assertIn("the plan is wrong", op["comment"])

    def test_supersede_settled_is_a_closure_candidate(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "t",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ]
        )
        plan = mutations.build_plan(proposal, snapshot, STATUS_ISSUE)
        self.assertEqual(len(plan["closure_candidates"]), 1)
        self.assertEqual(plan["closure_candidates"][0]["issue"], 42)
        self.assertEqual(plan["deferred"], [])
        # A relabel to 'superseded' applies immediately regardless of
        # settlement.
        self.assertEqual(
            plan["issue_mutations"][0]["set_coordination_label"], "superseded"
        )

    def test_supersede_unsettled_is_deferred_not_closed(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "t",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ],
            live_runs=[
                {
                    "id": 1,
                    "name": "ci",
                    "head_branch": "agent/42-fix",
                    "head_sha": "x",
                    "status": "in_progress",
                    "conclusion": None,
                    "workflow_id": 1,
                    "created_at": "",
                    "updated_at": "",
                    "html_url": "",
                }
            ],
        )
        plan = mutations.build_plan(proposal, snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertEqual(len(plan["deferred"]), 1)
        self.assertEqual(plan["deferred"][0]["issue"], 42)

    def test_reviewer_routing_open_emits_create_issue(self) -> None:
        proposal = _valid_proposal(
            reviewer_routing=[
                {
                    "token": "review-intent-gap",
                    "pull_request": 1,
                    "review_comment_url": "https://example/1",
                    "source_issue_action": "open",
                    "linked_source_issue": None,
                    "summary": "The requirement is ambiguous.",
                }
            ]
        )
        plan = mutations.build_plan(proposal, _snapshot(), STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"][0]["op"], "create_issue")

    def test_reviewer_routing_link_emits_add_comment(self) -> None:
        proposal = _valid_proposal(
            reviewer_routing=[
                {
                    "token": "review-intent-gap",
                    "pull_request": 1,
                    "review_comment_url": "https://example/1",
                    "source_issue_action": "link",
                    "linked_source_issue": 99,
                    "summary": "The requirement is ambiguous.",
                }
            ]
        )
        plan = mutations.build_plan(proposal, _snapshot(), STATUS_ISSUE)
        op = plan["issue_mutations"][0]
        self.assertEqual(op["op"], "add_comment")
        self.assertEqual(op["issue"], 99)

    def test_review_bad_plan_emits_no_direct_mutation(self) -> None:
        # review-bad-plan findings are expected to show up as a managed
        # issue 'relabel' proposal instead; the routing entry itself is
        # informational only.
        proposal = _valid_proposal(
            reviewer_routing=[
                {
                    "token": "review-bad-plan",
                    "pull_request": 1,
                    "review_comment_url": "https://example/1",
                    "managed_issue": 42,
                    "replan_summary": "replan",
                }
            ]
        )
        plan = mutations.build_plan(proposal, _snapshot(), STATUS_ISSUE)
        self.assertEqual(plan["issue_mutations"], [])

    def test_build_plan_raises_on_precondition_failure(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "relabel",
                    "issue": STATUS_ISSUE,
                    "coordination_label": "needs-replan",
                    "rationale": "should never be allowed",
                }
            ]
        )
        with self.assertRaises(mutations.PlanError):
            mutations.build_plan(proposal, _snapshot(), STATUS_ISSUE)


class IsSettledTests(unittest.TestCase):
    def test_settled_when_no_matching_branch(self) -> None:
        self.assertTrue(mutations._is_settled(42, [], []))

    def test_unsettled_when_pull_request_branch_matches(self) -> None:
        prs = [{"number": 1, "head": "agent/42-fix"}]
        self.assertFalse(mutations._is_settled(42, prs, []))

    def test_unsettled_when_run_branch_matches(self) -> None:
        runs = [{"head_branch": "issue/42-work"}]
        self.assertFalse(mutations._is_settled(42, [], runs))

    def test_settled_when_branch_references_a_different_issue(self) -> None:
        prs = [{"number": 1, "head": "agent/99-fix"}]
        self.assertTrue(mutations._is_settled(42, prs, []))


class RenderTests(unittest.TestCase):
    def test_build_status_comment_includes_digest_marker(self) -> None:
        proposal = _valid_proposal()
        plan = {"deferred": []}
        comment = mutations.build_status_comment(
            proposal, plan, [], "sha256:" + "c" * 64
        )
        self.assertIn("protobot-coordinator:state-digest:sha256:" + "c" * 64, comment)
        self.assertIn(MAIN_SHA, comment)

    def test_build_status_comment_without_digest_omits_marker(self) -> None:
        proposal = _valid_proposal()
        plan = {"deferred": []}
        comment = mutations.build_status_comment(proposal, plan, [], "")
        self.assertNotIn("state-digest", comment)

    def test_build_closure_comment_includes_all_links(self) -> None:
        comment = mutations.build_closure_comment(
            MAIN_SHA, "https://example/evidence", ["https://example/review"], "because"
        )
        self.assertIn(MAIN_SHA, comment)
        self.assertIn("https://example/evidence", comment)
        self.assertIn("https://example/review", comment)
        self.assertIn("because", comment)


class CliTests(unittest.TestCase):
    def test_plan_cli_fails_closed_on_schema_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proposal_path = tmp_path / "proposal.json"
            proposal_path.write_text(
                json.dumps({"schema_version": 2}), encoding="utf-8"
            )
            snapshot_dir = tmp_path / "snapshot"
            snapshot_dir.mkdir()
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "plan",
                    "--proposal",
                    str(proposal_path),
                    "--snapshot-dir",
                    str(snapshot_dir),
                    "--status-issue",
                    str(STATUS_ISSUE),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("error:", result.stderr)
            self.assertEqual(result.stdout, "")

    def test_plan_cli_emits_json_plan_for_a_valid_proposal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proposal_path = tmp_path / "proposal.json"
            proposal_path.write_text(json.dumps(_valid_proposal()), encoding="utf-8")
            snapshot_dir = tmp_path / "snapshot"
            snapshot_dir.mkdir()
            (snapshot_dir / "snapshot.json").write_text(
                json.dumps({"main_sha": MAIN_SHA, "status_issue_number": STATUS_ISSUE}),
                encoding="utf-8",
            )
            (snapshot_dir / "open-issues.json").write_text("[]", encoding="utf-8")
            (snapshot_dir / "open-pull-requests.json").write_text(
                "[]", encoding="utf-8"
            )
            (snapshot_dir / "live-runs.json").write_text("[]", encoding="utf-8")
            (snapshot_dir / "state-digest.txt").write_text(
                "sha256:" + "d" * 64, encoding="utf-8"
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "plan",
                    "--proposal",
                    str(proposal_path),
                    "--snapshot-dir",
                    str(snapshot_dir),
                    "--status-issue",
                    str(STATUS_ISSUE),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            plan = json.loads(result.stdout)
            self.assertEqual(plan["issue_mutations"], [])
            self.assertEqual(plan["evaluated_main_sha"], MAIN_SHA)
            self.assertEqual(plan["state_digest"], "sha256:" + "d" * 64)


if __name__ == "__main__":
    unittest.main()
