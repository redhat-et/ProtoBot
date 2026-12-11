"""Tests for `scripts/validate_coordinator_proposal.py` (issue #369).

Exercises the strict schema validator against the proposal contract
documented in `.fullsend/agents/protobot-coordinator.md` ("Proposal output
contract"): each valid variant of every object type must pass, and each
documented constraint must be independently enforced so an invalid proposal
is always caught before `.fullsend/scripts/post-protobot-coordinator.sh`
applies any mutation.
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import validate_coordinator_proposal as validator
else:
    import validate_coordinator_proposal as validator

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "validate_coordinator_proposal.py"


def _valid_proposal() -> dict:
    return {
        "schema_version": 1,
        "evaluated_main_sha": "a" * 40,
        "partial": False,
        "partial_reason": None,
        "reviewer_routing": [
            {
                "token": "review-intent-gap",
                "pull_request": 123,
                "review_comment_url": "https://example/pr/123#comment",
                "source_issue_action": "open",
                "linked_source_issue": None,
                "summary": "The requirement text is ambiguous.",
            },
            {
                "token": "review-bad-plan",
                "pull_request": 124,
                "review_comment_url": "https://example/pr/124#comment",
                "managed_issue": 456,
                "replan_summary": "Split the assignment by subsystem.",
            },
        ],
        "gap_accounting": [
            {
                "requirement_id": "REQ-API-00003",
                "disposition": "dependency-blocked",
                "managed_issue": 456,
                "blocking_issue": 123,
                "note": "Needs #123 to finish first.",
            },
            {
                "requirement_id": "REQ-API-00004",
                "disposition": "unassigned",
                "managed_issue": None,
                "blocking_issue": None,
                "note": "No queued, active, or blocked issue covers it.",
            },
        ],
        "managed_issue_proposals": [
            {
                "action": "create",
                "issue": None,
                "intent": "Cover REQ-API-00004",
                "requirements": ["REQ-API-00004"],
                "dependencies": [456],
                "coordination_label": "queued",
                "evidence_links": ["spec#1"],
                "rationale": "Gap with no existing coverage.",
            },
        ],
        "unresolved_items": [
            {
                "item_type": "finding",
                "reference": "https://example/pr/125#comment",
                "status": "unresolved",
                "details": "Cannot determine the target managed issue.",
            },
        ],
    }


class ValidateCoordinatorProposalTests(unittest.TestCase):
    def test_valid_proposal_has_no_errors(self) -> None:
        self.assertEqual(validator.validate_proposal(_valid_proposal()), [])

    def test_top_level_must_be_an_object(self) -> None:
        self.assertEqual(
            validator.validate_proposal([1, 2, 3]),
            ["proposal: top-level document must be a JSON object"],
        )

    def test_unexpected_top_level_field_is_rejected(self) -> None:
        proposal = _valid_proposal()
        proposal["extra"] = True
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("unexpected field" in e for e in errors))

    def test_wrong_schema_version_is_rejected(self) -> None:
        proposal = _valid_proposal()
        proposal["schema_version"] = 2
        errors = validator.validate_proposal(proposal)
        self.assertIn("proposal.schema_version: must be 1", errors)

    def test_malformed_sha_is_rejected(self) -> None:
        proposal = _valid_proposal()
        proposal["evaluated_main_sha"] = "not-a-sha"
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("evaluated_main_sha" in e for e in errors))

    def test_64_char_sha_is_accepted(self) -> None:
        proposal = _valid_proposal()
        proposal["evaluated_main_sha"] = "b" * 64
        self.assertEqual(validator.validate_proposal(proposal), [])

    def test_partial_true_requires_a_reason(self) -> None:
        proposal = _valid_proposal()
        proposal["partial"] = True
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("partial_reason" in e for e in errors))

    def test_partial_true_with_reason_is_accepted(self) -> None:
        proposal = _valid_proposal()
        proposal["partial"] = True
        proposal["partial_reason"] = "Ran out of time to resolve every finding."
        self.assertEqual(validator.validate_proposal(proposal), [])

    def test_partial_false_forbids_a_reason(self) -> None:
        proposal = _valid_proposal()
        proposal["partial_reason"] = "should not be here"
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("partial_reason" in e for e in errors))

    # -- reviewer_routing -----------------------------------------------

    def test_reviewer_routing_rejects_review_patch_token(self) -> None:
        proposal = _valid_proposal()
        proposal["reviewer_routing"] = [
            {
                "token": "review-patch",
                "pull_request": 1,
                "review_comment_url": "https://example/1",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("token" in e for e in errors))

    def test_reviewer_routing_link_requires_linked_source_issue(self) -> None:
        proposal = _valid_proposal()
        proposal["reviewer_routing"] = [
            {
                "token": "review-intent-gap",
                "pull_request": 1,
                "review_comment_url": "https://example/1",
                "source_issue_action": "link",
                "linked_source_issue": None,
                "summary": "gap",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("linked_source_issue" in e for e in errors))

    def test_reviewer_routing_open_forbids_linked_source_issue(self) -> None:
        proposal = _valid_proposal()
        proposal["reviewer_routing"] = [
            {
                "token": "review-intent-gap",
                "pull_request": 1,
                "review_comment_url": "https://example/1",
                "source_issue_action": "open",
                "linked_source_issue": 42,
                "summary": "gap",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("linked_source_issue" in e for e in errors))

    def test_reviewer_routing_bad_plan_rejects_intent_gap_fields(self) -> None:
        proposal = _valid_proposal()
        proposal["reviewer_routing"] = [
            {
                "token": "review-bad-plan",
                "pull_request": 1,
                "review_comment_url": "https://example/1",
                "managed_issue": 42,
                "replan_summary": "replan",
                "summary": "should not be here",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("unexpected field" in e for e in errors))

    # -- gap_accounting ---------------------------------------------------

    def test_gap_accounting_unassigned_forbids_managed_issue(self) -> None:
        proposal = _valid_proposal()
        proposal["gap_accounting"] = [
            {
                "requirement_id": "REQ-API-00004",
                "disposition": "unassigned",
                "managed_issue": 42,
                "blocking_issue": None,
                "note": "note",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("managed_issue" in e for e in errors))

    def test_gap_accounting_active_requires_managed_issue(self) -> None:
        proposal = _valid_proposal()
        proposal["gap_accounting"] = [
            {
                "requirement_id": "REQ-API-00004",
                "disposition": "active",
                "managed_issue": None,
                "blocking_issue": None,
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("managed_issue" in e for e in errors))

    def test_gap_accounting_dependency_blocked_requires_note(self) -> None:
        proposal = _valid_proposal()
        proposal["gap_accounting"] = [
            {
                "requirement_id": "REQ-API-00004",
                "disposition": "dependency-blocked",
                "managed_issue": 1,
                "blocking_issue": 2,
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any(".note" in e for e in errors))

    def test_gap_accounting_invalid_requirement_id_is_rejected(self) -> None:
        proposal = _valid_proposal()
        proposal["gap_accounting"] = [
            {
                "requirement_id": "not-a-req-id",
                "disposition": "unassigned",
                "managed_issue": None,
                "blocking_issue": None,
                "note": "note",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("requirement_id" in e for e in errors))

    # -- managed_issue_proposals -------------------------------------------

    def test_create_requires_null_issue(self) -> None:
        proposal = _valid_proposal()
        proposal["managed_issue_proposals"][0]["issue"] = 1
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("issue" in e for e in errors))

    def test_update_requires_an_issue_number(self) -> None:
        proposal = _valid_proposal()
        proposal["managed_issue_proposals"] = [
            {
                "action": "update",
                "issue": 789,
                "intent": "Cover REQ-API-00003",
                "requirements": ["REQ-API-00003"],
                "dependencies": [],
                "coordination_label": "queued",
                "evidence_links": [],
                "rationale": "grounded",
            }
        ]
        self.assertEqual(validator.validate_proposal(proposal), [])

    def test_relabel_forbids_scope_fields(self) -> None:
        proposal = _valid_proposal()
        proposal["managed_issue_proposals"] = [
            {
                "action": "relabel",
                "issue": 789,
                "coordination_label": "needs-replan",
                "rationale": "the plan is wrong",
                "intent": "should not be allowed",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("unexpected field" in e for e in errors))

    def test_relabel_only_allows_needs_replan(self) -> None:
        proposal = _valid_proposal()
        proposal["managed_issue_proposals"] = [
            {
                "action": "relabel",
                "issue": 789,
                "coordination_label": "superseded",
                "rationale": "the plan is wrong",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("needs-replan" in e for e in errors))

    def test_split_requires_at_least_two_resulting_issues(self) -> None:
        proposal = _valid_proposal()
        proposal["managed_issue_proposals"] = [
            {
                "action": "split",
                "issue": 790,
                "resulting_issues": [
                    {
                        "intent": "first",
                        "requirements": ["REQ-API-00005"],
                        "dependencies": [],
                        "coordination_label": "queued",
                        "evidence_links": [],
                    }
                ],
                "rationale": "split rationale",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("resulting_issues" in e for e in errors))

    def test_combine_requires_at_least_two_source_issues(self) -> None:
        proposal = _valid_proposal()
        proposal["managed_issue_proposals"] = [
            {
                "action": "combine",
                "source_issues": [791],
                "resulting_issues": [
                    {
                        "intent": "combined",
                        "requirements": ["REQ-API-00007"],
                        "dependencies": [],
                        "coordination_label": "queued",
                        "evidence_links": [],
                    }
                ],
                "rationale": "combine rationale",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("source_issues" in e for e in errors))

    def test_supersede_requires_replacement_issues(self) -> None:
        proposal = _valid_proposal()
        proposal["managed_issue_proposals"] = [
            {
                "action": "supersede",
                "issue": 793,
                "coordination_label": "superseded",
                "replacement_issues": [],
                "rationale": "superseded rationale",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("replacement_issues" in e for e in errors))

    def test_unknown_action_is_rejected(self) -> None:
        proposal = _valid_proposal()
        proposal["managed_issue_proposals"] = [{"action": "delete", "issue": 1}]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("action" in e for e in errors))

    # -- unresolved_items -----------------------------------------------

    def test_unresolved_item_requires_known_item_type(self) -> None:
        proposal = _valid_proposal()
        proposal["unresolved_items"] = [
            {
                "item_type": "bogus",
                "reference": "ref",
                "status": "unresolved",
                "details": "details",
            }
        ]
        errors = validator.validate_proposal(proposal)
        self.assertTrue(any("item_type" in e for e in errors))

    # -- deep copy sanity (schema validation must not mutate its input) --

    def test_validation_does_not_mutate_the_input(self) -> None:
        proposal = _valid_proposal()
        before = copy.deepcopy(proposal)
        validator.validate_proposal(proposal)
        self.assertEqual(proposal, before)

    # -- CLI ----------------------------------------------------------------

    def test_cli_exits_zero_for_a_valid_proposal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "proposal.json"
            path.write_text(json.dumps(_valid_proposal()), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("OK", result.stdout)

    def test_cli_exits_nonzero_and_lists_errors_for_an_invalid_proposal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "proposal.json"
            path.write_text(json.dumps({"schema_version": 2}), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("error:", result.stderr)

    def test_cli_exits_nonzero_for_malformed_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "proposal.json"
            path.write_text("{not json", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(SCRIPT), str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("not valid JSON", result.stderr)


class IsManagedIssueTests(unittest.TestCase):
    """Direct unit tests for is_managed_issue (issue #1024)."""

    def test_list_with_coordination_label_is_managed(self) -> None:
        for label in validator.COORDINATION_LABELS:
            with self.subTest(label=label):
                self.assertTrue(validator.is_managed_issue([label]))
                self.assertTrue(validator.is_managed_issue(["bug", label]))

    def test_set_with_coordination_label_is_managed(self) -> None:
        for label in validator.COORDINATION_LABELS:
            with self.subTest(label=label):
                self.assertTrue(validator.is_managed_issue({label}))
                self.assertTrue(validator.is_managed_issue({"bug", label}))

    def test_assignment_active_label_only_is_managed(self) -> None:
        active = validator.ASSIGNMENT_ACTIVE_LABEL
        self.assertTrue(validator.is_managed_issue([active]))
        self.assertTrue(validator.is_managed_issue({active}))
        self.assertTrue(validator.is_managed_issue(["bug", active]))
        self.assertTrue(validator.is_managed_issue({"bug", active}))

    def test_unmanaged_labels_are_not_managed(self) -> None:
        self.assertFalse(validator.is_managed_issue([]))
        self.assertFalse(validator.is_managed_issue(set()))
        self.assertFalse(validator.is_managed_issue(["bug", "enhancement"]))
        self.assertFalse(validator.is_managed_issue({"bug", "documentation"}))

    def test_frozenset_and_tuple_collections_are_supported(self) -> None:
        self.assertTrue(
            validator.is_managed_issue(frozenset([validator.ASSIGNMENT_ACTIVE_LABEL]))
        )
        self.assertTrue(validator.is_managed_issue(("queued", "bug")))
        self.assertFalse(validator.is_managed_issue(frozenset(["bug"])))
        self.assertFalse(validator.is_managed_issue(("bug", "wontfix")))


if __name__ == "__main__":
    unittest.main()
