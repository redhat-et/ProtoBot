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

COVERS = ("scripts/validate_coordinator_proposal.py",)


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

    def test_missing_staged_main_sha_is_rejected(self) -> None:
        snapshot = _snapshot()
        del snapshot["snapshot"]["main_sha"]
        errors = mutations.check_preconditions(
            _valid_proposal(), snapshot, STATUS_ISSUE
        )
        self.assertTrue(any("staged snapshot is missing main_sha" in e for e in errors))

    def test_empty_staged_main_sha_is_rejected(self) -> None:
        snapshot = _snapshot()
        snapshot["snapshot"]["main_sha"] = ""
        errors = mutations.check_preconditions(
            _valid_proposal(), snapshot, STATUS_ISSUE
        )
        self.assertTrue(any("staged snapshot is missing main_sha" in e for e in errors))

    def test_missing_staged_status_issue_is_rejected(self) -> None:
        snapshot = _snapshot()
        del snapshot["snapshot"]["status_issue_number"]
        errors = mutations.check_preconditions(
            _valid_proposal(), snapshot, STATUS_ISSUE
        )
        self.assertTrue(
            any("staged snapshot is missing status_issue_number" in e for e in errors)
        )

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

    def test_update_rejects_pull_request(self) -> None:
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
                    "title": "pr",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": True,
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("is a pull request, not a managed issue" in e for e in errors)
        )

    def test_relabel_rejects_pull_request(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "relabel",
                    "issue": 42,
                    "coordination_label": "needs-replan",
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "pr",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": True,
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("is a pull request, not a managed issue" in e for e in errors)
        )

    def test_relabel_rejects_issue_not_in_snapshot(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "relabel",
                    "issue": 9999,
                    "coordination_label": "needs-replan",
                    "rationale": "r",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(
            any(
                "managed_issue_proposals[0].issue: #9999 is not an existing open issue"
                in e
                for e in errors
            )
        )

    def test_supersede_rejects_pull_request(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "pr",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": True,
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("is a pull request, not a managed issue" in e for e in errors)
        )

    def test_supersede_rejects_replacement_issue_that_is_a_pull_request(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
                {
                    "number": 43,
                    "title": "pr",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": True,
                },
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("is a pull request, not a managed issue" in e for e in errors)
        )

    def test_supersede_rejects_assignment_active_issue(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued", "assignment-active"],
                    "pull_request": False,
                },
                {
                    "number": 43,
                    "title": "replacement",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("assignment-active" in e for e in errors))

    def test_supersede_rejects_unmanaged_source_issue(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 100,
                    "coordination_label": "superseded",
                    "replacement_issues": [101],
                    "rationale": "superseded by #101",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 100,
                    "title": "unmanaged source issue",
                    "state": "open",
                    "labels": [],
                    "pull_request": False,
                },
                {
                    "number": 101,
                    "title": "replacement",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
            ],
            source_ask_inventory=[
                {"source_issue": 100, "ask_id": "ASK-1", "verified": False}
            ],
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "managed_issue_proposals[0].issue: #100 is not a managed issue" in e
                for e in errors
            ),
            f"Expected managed issue rejection, got: {errors}",
        )

    def test_duplicate_requirements_within_entry_reported(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "x",
                    "requirements": ["REQ-API-00001", "REQ-API-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(any("duplicate requirement ID" in e for e in errors))
        self.assertFalse(
            any("claimed by more than one proposal entry" in e for e in errors)
        )

    def test_reviewer_routing_link_to_pull_request_is_rejected(self) -> None:
        proposal = _valid_proposal(
            reviewer_routing=[
                {
                    "token": "review-intent-gap",
                    "pull_request": 1,
                    "review_comment_url": "https://example/1",
                    "source_issue_action": "link",
                    "linked_source_issue": 42,
                    "summary": "gap",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "pr",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": True,
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("is a pull request, not a managed issue" in e for e in errors)
        )

    def test_reviewer_routing_link_rejects_target_not_in_snapshot(self) -> None:
        proposal = _valid_proposal(
            reviewer_routing=[
                {
                    "token": "review-intent-gap",
                    "pull_request": 1,
                    "review_comment_url": "https://example/1",
                    "source_issue_action": "link",
                    "linked_source_issue": 8888,
                    "summary": "gap",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(
            any(
                "reviewer_routing[0].linked_source_issue: #8888 is not an existing open issue"
                in e
                for e in errors
            )
        )

    def test_reviewer_routing_bad_plan_rejects_target_not_in_snapshot(self) -> None:
        proposal = _valid_proposal(
            reviewer_routing=[
                {
                    "token": "review-bad-plan",
                    "pull_request": 1,
                    "review_comment_url": "https://example/1",
                    "managed_issue": 7777,
                    "replan_summary": "bad plan",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(
            any(
                "reviewer_routing[0].managed_issue: #7777 is not an existing open issue"
                in e
                for e in errors
            )
        )

    def test_reviewer_routing_bad_plan_rejects_pull_request(self) -> None:
        proposal = _valid_proposal(
            reviewer_routing=[
                {
                    "token": "review-bad-plan",
                    "pull_request": 1,
                    "review_comment_url": "https://example/1",
                    "managed_issue": 42,
                    "replan_summary": "bad plan",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "pr",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": True,
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "reviewer_routing[0].managed_issue: #42 is a pull request, not a managed issue"
                in e
                for e in errors
            )
        )

    def test_split_requires_existing_open_issue(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "split",
                    "issue": 42,
                    "resulting_issues": [
                        {
                            "intent": "split 1",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                        {
                            "intent": "split 2",
                            "requirements": ["REQ-002"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                    ],
                    "rationale": "split rationale",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(any("not an existing open issue" in e for e in errors))

    def test_split_rejects_pull_request(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "split",
                    "issue": 42,
                    "resulting_issues": [
                        {
                            "intent": "split 1",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                    ],
                    "rationale": "split rationale",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "pr",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": True,
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("is a pull request, not a managed issue" in e for e in errors)
        )

    def test_split_requires_queued_label(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "split",
                    "issue": 42,
                    "resulting_issues": [
                        {
                            "intent": "split 1",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                    ],
                    "rationale": "split rationale",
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

    def test_split_rejects_assignment_active_issue(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "split",
                    "issue": 42,
                    "resulting_issues": [
                        {
                            "intent": "split 1",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                    ],
                    "rationale": "split rationale",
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

    def test_split_rejects_overlapping_requirements(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "split",
                    "issue": 42,
                    "resulting_issues": [
                        {
                            "intent": "split 1",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                        {
                            "intent": "split 2",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                    ],
                    "rationale": "split rationale",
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
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("claimed by more than one" in e for e in errors))

    def test_combine_requires_existing_open_issues(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "combine",
                    "source_issues": [42, 43],
                    "resulting_issues": [
                        {
                            "intent": "combined",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        }
                    ],
                    "rationale": "combine rationale",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, _snapshot(), STATUS_ISSUE)
        self.assertTrue(any("not an existing open issue" in e for e in errors))

    def test_combine_rejects_pull_request(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "combine",
                    "source_issues": [42, 43],
                    "resulting_issues": [
                        {
                            "intent": "combined",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        }
                    ],
                    "rationale": "combine rationale",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
                {
                    "number": 43,
                    "title": "pr",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": True,
                },
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("is a pull request, not a managed issue" in e for e in errors)
        )

    def test_combine_requires_queued_label(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "combine",
                    "source_issues": [42, 43],
                    "resulting_issues": [
                        {
                            "intent": "combined",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        }
                    ],
                    "rationale": "combine rationale",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
                {
                    "number": 43,
                    "title": "not queued",
                    "state": "open",
                    "labels": [],
                    "pull_request": False,
                },
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("'queued' coordination" in e for e in errors))

    def test_combine_rejects_assignment_active_issue(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "combine",
                    "source_issues": [42, 43],
                    "resulting_issues": [
                        {
                            "intent": "combined",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        }
                    ],
                    "rationale": "combine rationale",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
                {
                    "number": 43,
                    "title": "active",
                    "state": "open",
                    "labels": ["queued", "assignment-active"],
                    "pull_request": False,
                },
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("assignment-active" in e for e in errors))

    def test_combine_rejects_overlapping_requirements(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "combine",
                    "source_issues": [42, 43],
                    "resulting_issues": [
                        {
                            "intent": "combined 1",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                        {
                            "intent": "combined 2",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                    ],
                    "rationale": "combine rationale",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed 1",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
                {
                    "number": 43,
                    "title": "managed 2",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("claimed by more than one" in e for e in errors))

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

    def test_create_rejects_requirement_already_held_by_existing_issue(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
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
                    "number": 10,
                    "title": "t",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\n",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("already held by existing managed issue #10" in e for e in errors)
        )

    def test_update_of_the_holding_issue_itself_is_not_an_overlap(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "update",
                    "issue": 10,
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
                    "number": 10,
                    "title": "t",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\n",
                }
            ]
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_unverified_existing_issue_scope_is_rejected(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
                    "requirements": ["REQ-API-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        for unverified_body in (
            None,
            "Intent: something\n",
            "Requirements: INVALID_REQ\n",
        ):
            with self.subTest(body=unverified_body):
                snapshot = _snapshot(
                    open_issues=[
                        {
                            "number": 10,
                            "title": "t",
                            "state": "open",
                            "labels": ["queued"],
                            "pull_request": False,
                            "body": unverified_body,
                        }
                    ]
                )
                errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
                self.assertTrue(
                    any("#10: scope could not be verified" in e for e in errors)
                )

    def test_unverified_existing_managed_issue_scope_rejects_non_overlapping_claim(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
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
                    "number": 10,
                    "title": "valid managed issue",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-STORAGE-00001\n",
                },
                {
                    "number": 11,
                    "title": "malformed managed issue",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: INVALID_REQ_ID\n",
                },
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("#11: scope could not be verified" in e for e in errors))

    def test_unmanaged_open_issue_without_requirements_is_skipped(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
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
                    "number": 10,
                    "title": "Bug report",
                    "state": "open",
                    "labels": ["bug", "triage"],
                    "pull_request": False,
                    "body": "This is an unmanaged open issue with no Requirements line.\n",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertEqual(errors, [])

    def test_existing_requirement_holders_skips_unmanaged_issues(self) -> None:
        holders, errors = mutations._existing_requirement_holders(
            open_issues=[
                {
                    "number": 10,
                    "title": "Bug report",
                    "state": "open",
                    "labels": ["bug"],
                    "pull_request": False,
                    "body": None,
                },
                {
                    "number": 11,
                    "title": "Discussion",
                    "state": "open",
                    "labels": [],
                    "pull_request": False,
                    "body": "No scope here",
                },
                {
                    "number": 12,
                    "title": "Managed issue",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\n",
                },
                {
                    "number": 13,
                    "title": "Active assignment issue",
                    "state": "open",
                    "labels": ["assignment-active"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\n",
                },
            ],
            status_issue_number=STATUS_ISSUE,
            exclude_numbers=set(),
        )
        self.assertEqual(errors, [])
        self.assertEqual(
            holders,
            {"REQ-API-00001": 12, "REQ-API-00002": 13},
        )

    def test_split_resulting_issue_rejects_requirement_held_by_other_existing_issue(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "split",
                    "issue": 10,
                    "resulting_issues": [
                        {
                            "intent": "part 1",
                            "requirements": ["REQ-API-00001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                        {
                            "intent": "part 2",
                            "requirements": ["REQ-API-00002"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                    ],
                    "rationale": "split into two",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 10,
                    "title": "split source",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\n",
                },
                {
                    "number": 20,
                    "title": "other holder",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\n",
                },
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("already held by existing managed issue #20" in e for e in errors)
        )

    def test_split_resulting_issue_permits_requirement_held_by_source_issue(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "split",
                    "issue": 10,
                    "resulting_issues": [
                        {
                            "intent": "part 1",
                            "requirements": ["REQ-API-00001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                        {
                            "intent": "part 2",
                            "requirements": ["REQ-API-00002"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                    ],
                    "rationale": "split into two",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 10,
                    "title": "split source",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001, REQ-API-00002\n",
                }
            ]
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_combine_resulting_issue_rejects_requirement_held_by_non_source_issue(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "combine",
                    "source_issues": [10, 11],
                    "resulting_issues": [
                        {
                            "intent": "combined",
                            "requirements": ["REQ-API-00001", "REQ-API-00002"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        }
                    ],
                    "rationale": "combine two issues",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 10,
                    "title": "source 1",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\n",
                },
                {
                    "number": 11,
                    "title": "source 2",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00003\n",
                },
                {
                    "number": 20,
                    "title": "other holder",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\n",
                },
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("already held by existing managed issue #20" in e for e in errors)
        )

    def test_combine_resulting_issue_permits_requirements_held_by_source_issues(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "combine",
                    "source_issues": [10, 11],
                    "resulting_issues": [
                        {
                            "intent": "combined",
                            "requirements": ["REQ-API-00001", "REQ-API-00002"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        }
                    ],
                    "rationale": "combine two issues",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 10,
                    "title": "source 1",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\n",
                },
                {
                    "number": 11,
                    "title": "source 2",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\n",
                },
            ]
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_requirement_reference_unknown_to_evidence_report_is_rejected(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
                    "requirements": ["REQ-ZZZ-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            }
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("not an active requirement" in e for e in errors))

    def test_requirement_reference_check_skipped_when_evidence_report_empty(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
                    "requirements": ["REQ-ZZZ-00001"],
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

    def test_requirement_reference_and_gap_accounting_skipped_when_evidence_report_incomplete(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
                    "requirements": ["REQ-ZZZ-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(
            evidence_report={
                "status": "incomplete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "incomplete"}
                ],
            }
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_requirement_reference_and_gap_accounting_skipped_when_evidence_report_malformed(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
                    "requirements": ["REQ-ZZZ-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        for malformed in (
            "not-a-dict",
            {"status": "complete", "requirements": "not-a-list"},
            {"status": "complete", "requirements": ["not-a-dict"]},
        ):
            with self.subTest(malformed=malformed):
                snapshot = _snapshot(evidence_report=malformed)
                self.assertEqual(
                    mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE),
                    [],
                )

    def test_gap_accounting_missing_entry_for_failing_requirement_is_rejected(
        self,
    ) -> None:
        snapshot = _snapshot(
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            }
        )
        errors = mutations.check_preconditions(
            _valid_proposal(), snapshot, STATUS_ISSUE
        )
        self.assertTrue(
            any(
                "REQ-API-00001 without passing evidence is not accounted for" in e
                for e in errors
            )
        )

    def test_gap_accounting_not_required_for_passing_requirement(self) -> None:
        snapshot = _snapshot(
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "passing"}
                ],
            }
        )
        self.assertEqual(
            mutations.check_preconditions(_valid_proposal(), snapshot, STATUS_ISSUE), []
        )

    def test_gap_accounting_duplicate_entry_is_rejected(self) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "unassigned",
                    "managed_issue": None,
                    "blocking_issue": None,
                    "note": "n",
                },
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "unassigned",
                    "managed_issue": None,
                    "blocking_issue": None,
                    "note": "n",
                },
            ]
        )
        snapshot = _snapshot(
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            }
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(any("accounted for more than once" in e for e in errors))

    def test_gap_accounting_unknown_requirement_id_is_rejected(self) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-ZZZ-00001",
                    "disposition": "unassigned",
                    "managed_issue": None,
                    "blocking_issue": None,
                    "note": "n",
                }
            ]
        )
        snapshot = _snapshot(
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            }
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].requirement_id" in e
                and "not an active requirement" in e
                for e in errors
            )
        )

    def test_empty_requirements_list_in_complete_evidence_report_treats_all_claims_as_inactive(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
                    "requirements": ["REQ-ZZZ-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(evidence_report={"status": "complete", "requirements": []})
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "REQ-ZZZ-00001 is not an active requirement in the staged evidence report"
                in e
                for e in errors
            )
        )
        # An empty proposal with zero active requirements passes
        self.assertEqual(
            mutations.check_preconditions(_valid_proposal(), snapshot, STATUS_ISSUE),
            [],
        )

    def test_diagnostic_emission_order_requirement_reference_before_gap_evidence(
        self,
    ) -> None:
        """`check_preconditions` emits requirement-reference errors before
        gap-accounting-evidence errors (canonical order documented on
        `check_preconditions`; regression test for issue #1073, where a
        refactoring in PR #1047 inverted this order undetected).
        """
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new",
                    "requirements": ["REQ-INVALID-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ]
        )
        snapshot = _snapshot(
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            }
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        expected_ref_error = (
            "managed_issue_proposals[0] (create): REQ-INVALID-00001 is not an "
            "active requirement in the staged evidence report"
        )
        expected_gap_error = (
            "gap_accounting: active requirement REQ-API-00001 without passing "
            "evidence is not accounted for"
        )
        self.assertEqual(errors, [expected_ref_error, expected_gap_error])

    def test_gap_accounting_nonexistent_managed_issue_is_rejected(self) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "active",
                    "managed_issue": 9999,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            }
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #9999 is not an existing open issue"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_pull_request_managed_issue_is_rejected(self) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "active",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "pr",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": True,
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #42 is a pull request, not a managed issue"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_nonexistent_blocking_issue_is_rejected(self) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 9999,
                    "note": "blocked",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: #9999\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].blocking_issue: #9999 is not an existing open issue"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_pull_request_blocking_issue_is_rejected(self) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: #43\n",
                },
                {
                    "number": 43,
                    "title": "pr",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": True,
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].blocking_issue: #43 is a pull request, not a managed issue"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_managed_issue_mismatch_with_proposal_update_is_rejected(
        self,
    ) -> None:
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
            ],
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "active",
                    "managed_issue": 43,
                    "blocking_issue": None,
                }
            ],
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed1",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
                {
                    "number": 43,
                    "title": "managed2",
                    "state": "open",
                    "labels": ["assignment-active"],
                    "pull_request": False,
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #43 does not match proposal update #42 claiming REQ-API-00001"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_managed_issue_not_holding_requirement_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "active",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["assignment-active"],
                    "pull_request": False,
                    "body": "Requirements: REQ-OTHER-00002\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #42 does not hold requirement REQ-API-00001"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_managed_issue_holding_requirement_is_accepted(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "active",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["assignment-active"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_gap_accounting_managed_issue_missing_body_is_rejected(self) -> None:
        for missing_body in (None, ""):
            with self.subTest(body=missing_body):
                proposal = _valid_proposal(
                    gap_accounting=[
                        {
                            "requirement_id": "REQ-API-00001",
                            "disposition": "queued",
                            "managed_issue": 42,
                            "blocking_issue": None,
                        }
                    ]
                )
                snapshot = _snapshot(
                    open_issues=[
                        {
                            "number": 42,
                            "title": "managed",
                            "state": "open",
                            "labels": ["queued"],
                            "pull_request": False,
                            "body": missing_body,
                        }
                    ],
                    evidence_report={
                        "status": "complete",
                        "requirements": [
                            {"requirement_id": "REQ-API-00001", "status": "failing"}
                        ],
                    },
                )
                errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
                self.assertTrue(
                    any(
                        "gap_accounting[0].managed_issue: #42 scope could not be verified (missing_body)"
                        in e
                        for e in errors
                    )
                )

    def test_gap_accounting_managed_issue_missing_requirements_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "queued",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Intent: cover gap\nDependencies: none\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #42 scope could not be verified (missing_requirements)"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_managed_issue_invalid_requirements_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "queued",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: INVALID_REQ\nDependencies: none\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #42 scope could not be verified (invalid_requirements)"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_queued_disposition_requires_queued_label(self) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "queued",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["ready-to-code"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: none\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #42 does not carry the 'queued' label for disposition 'queued'"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_queued_disposition_with_queued_label_is_accepted(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "queued",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: none\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_gap_accounting_active_disposition_requires_assignment_active_label(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "active",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: none\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #42 does not carry the 'assignment-active' label for disposition 'active'"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_active_disposition_with_assignment_active_label_is_accepted(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "active",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["assignment-active"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: none\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_gap_accounting_managed_issue_with_needs_replan_is_rejected(self) -> None:
        # A needs-replan issue without queued is rejected for missing the queued label
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "queued",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["needs-replan"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: none\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #42 does not carry the 'queued' label for disposition 'queued'"
                in e
                for e in errors
            )
        )
        # Even if carrying queued, a needs-replan label is rejected
        snapshot["open_issues"][0]["labels"] = ["queued", "needs-replan"]
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #42 carries 'needs-replan'; a needs-replan issue must not serve as the recorded home of a requirement"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_managed_issue_with_superseded_is_rejected(self) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "queued",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["superseded"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: none\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "carries 'superseded'; a superseded issue must not serve as the recorded home of a requirement"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_managed_issue_unlabeled_is_rejected(self) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "queued",
                    "managed_issue": 42,
                    "blocking_issue": None,
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": [],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: none\n",
                }
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #42 is not a managed issue" in e
                for e in errors
            )
        )

    def test_gap_accounting_dependency_blocked_with_valid_dependency_is_accepted(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: #43\n",
                },
                {
                    "number": 43,
                    "title": "blocker",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_gap_accounting_dependency_blocked_missing_dependency_line_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\n",
                },
                {
                    "number": 43,
                    "title": "blocker",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\nDependencies: none\n",
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].managed_issue: #42 is missing a Dependencies: line"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_dependency_blocked_unresolvable_dependency_line_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: invalid-deps\n",
                },
                {
                    "number": 43,
                    "title": "blocker",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\nDependencies: none\n",
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].blocking_issue: #43 does not appear in #42 Dependencies: list"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_dependency_blocked_blocker_not_in_dependencies_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: #44\n",
                },
                {
                    "number": 43,
                    "title": "blocker",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\nDependencies: none\n",
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].blocking_issue: #43 does not appear in #42 Dependencies: list"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_dependency_blocked_dependencies_none_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: none\n",
                },
                {
                    "number": 43,
                    "title": "blocker",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\nDependencies: none\n",
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].blocking_issue: #43 does not appear in #42 Dependencies: list"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_dependency_blocked_blocking_issue_not_managed_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: #43\n",
                },
                {
                    "number": 43,
                    "title": "blocker",
                    "state": "open",
                    "labels": [],
                    "pull_request": False,
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].blocking_issue: #43 is not a managed issue" in e
                for e in errors
            )
        )

    def test_gap_accounting_dependency_blocked_annotated_dependency_line_is_accepted(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: blocked by #43 (external)\n",
                },
                {
                    "number": 43,
                    "title": "blocker",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_gap_accounting_dependency_blocked_empty_dependency_line_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies:\n",
                },
                {
                    "number": 43,
                    "title": "blocker",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\nDependencies: none\n",
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].blocking_issue: #43 does not appear in #42 Dependencies: list"
                in e
                for e in errors
            )
        )

    def test_gap_accounting_dependency_blocked_proposal_update_blocker_listed_is_accepted(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "update",
                    "issue": 42,
                    "intent": "x",
                    "requirements": ["REQ-API-00001"],
                    "dependencies": [43],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ],
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ],
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\n",
                },
                {
                    "number": 43,
                    "title": "blocker",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\nDependencies: none\n",
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_gap_accounting_dependency_blocked_proposal_update_missing_blocker_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "update",
                    "issue": 42,
                    "intent": "x",
                    "requirements": ["REQ-API-00001"],
                    "dependencies": [99],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "r",
                }
            ],
            gap_accounting=[
                {
                    "requirement_id": "REQ-API-00001",
                    "disposition": "dependency-blocked",
                    "managed_issue": 42,
                    "blocking_issue": 43,
                    "note": "blocked",
                }
            ],
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "managed",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\n",
                },
                {
                    "number": 43,
                    "title": "blocker",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00002\nDependencies: none\n",
                },
            ],
            evidence_report={
                "status": "complete",
                "requirements": [
                    {"requirement_id": "REQ-API-00001", "status": "failing"}
                ],
            },
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "gap_accounting[0].blocking_issue: #43 does not appear in proposal update #42 dependencies"
                in e
                for e in errors
            )
        )

    def test_rewritten_issue_numbers_includes_supersede_targets(self) -> None:
        proposal = {
            "managed_issue_proposals": [
                {"action": "update", "issue": 1},
                {"action": "split", "issue": 2},
                {"action": "combine", "source_issues": [3, 4]},
                {"action": "supersede", "issue": 5},
                {"action": "create", "issue": None},
                {"action": "relabel", "issue": 6},
            ]
        }
        self.assertEqual(
            mutations._rewritten_issue_numbers(proposal),
            {1, 2, 3, 4, 5},
        )

    def test_create_reclaiming_superseded_issue_requirement_is_accepted(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new replacement issue",
                    "requirements": ["REQ-API-00001"],
                    "dependencies": [],
                    "coordination_label": "queued",
                    "evidence_links": [],
                    "rationale": "recreate",
                },
                {
                    "action": "supersede",
                    "issue": 10,
                    "replacement_issues": [],
                    "rationale": "retire old issue",
                },
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 10,
                    "title": "old issue to supersede",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: none\n",
                }
            ]
        )
        self.assertEqual(
            mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE), []
        )

    def test_create_reclaiming_existing_requirement_without_supersede_is_rejected(
        self,
    ) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "create",
                    "issue": None,
                    "intent": "new issue",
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
                    "number": 10,
                    "title": "existing holder",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                    "body": "Requirements: REQ-API-00001\nDependencies: none\n",
                }
            ]
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any("already held by existing managed issue #10" in e for e in errors)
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
        self.assertEqual(plan["issue_mutations"], [])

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
                },
                {
                    "number": 43,
                    "title": "replacement",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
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
        self.assertEqual(plan["issue_mutations"], [])

    def test_supersede_derives_reviewer_links_from_routing_and_comments(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "supersede",
                    "issue": 42,
                    "coordination_label": "superseded",
                    "replacement_issues": [43],
                    "rationale": "replaced by #43",
                }
            ],
            reviewer_routing=[
                {
                    "token": "review-bad-plan",
                    "pull_request": 778,
                    "review_comment_url": "https://example/review/1",
                    "managed_issue": 42,
                    "replan_summary": "gap",
                }
            ],
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "old",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
                {
                    "number": 43,
                    "title": "new",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
            ],
            review_comments=[
                {
                    "html_url": "https://example/comment/2",
                    "body": "Relates to issue 43 and needs review",
                }
            ],
        )
        plan = mutations.build_plan(proposal, snapshot, STATUS_ISSUE)
        self.assertEqual(len(plan["closure_candidates"]), 1)
        candidate = plan["closure_candidates"][0]
        self.assertIn("https://example/review/1", candidate["reviewer_links"])
        self.assertIn("https://example/comment/2", candidate["reviewer_links"])

    def test_split_plan_generates_create_mutations_and_comment(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "split",
                    "issue": 42,
                    "resulting_issues": [
                        {
                            "intent": "part 1",
                            "requirements": ["REQ-001"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                        {
                            "intent": "part 2",
                            "requirements": ["REQ-002"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        },
                    ],
                    "rationale": "too large",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "large",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ]
        )
        plan = mutations.build_plan(proposal, snapshot, STATUS_ISSUE)
        ops = plan["issue_mutations"]
        self.assertEqual(len(ops), 3)
        self.assertEqual(ops[0]["op"], "create_issue")
        self.assertEqual(ops[0]["title"], "part 1")
        self.assertEqual(ops[1]["op"], "create_issue")
        self.assertEqual(ops[1]["title"], "part 2")
        self.assertEqual(ops[2]["op"], "add_comment")
        self.assertEqual(ops[2]["issue"], 42)
        self.assertIn(
            "Split by the protobot-coordinator into 2 new issue(s)",
            ops[2]["body"],
        )

    def test_combine_plan_generates_create_mutations_and_comments(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "combine",
                    "source_issues": [42, 43],
                    "resulting_issues": [
                        {
                            "intent": "combined",
                            "requirements": ["REQ-001", "REQ-002"],
                            "dependencies": [],
                            "coordination_label": "queued",
                            "evidence_links": [],
                        }
                    ],
                    "rationale": "related work",
                }
            ]
        )
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 42,
                    "title": "part a",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
                {
                    "number": 43,
                    "title": "part b",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
            ]
        )
        plan = mutations.build_plan(proposal, snapshot, STATUS_ISSUE)
        ops = plan["issue_mutations"]
        self.assertEqual(len(ops), 3)
        self.assertEqual(ops[0]["op"], "create_issue")
        self.assertEqual(ops[0]["title"], "combined")
        self.assertEqual(ops[1]["op"], "add_comment")
        self.assertEqual(ops[1]["issue"], 42)
        self.assertEqual(ops[2]["op"], "add_comment")
        self.assertEqual(ops[2]["issue"], 43)
        self.assertIn("Combined by the protobot-coordinator with [43]", ops[1]["body"])
        self.assertIn("Combined by the protobot-coordinator with [42]", ops[2]["body"])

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
        snapshot = _snapshot(
            open_issues=[
                {
                    "number": 99,
                    "title": "t",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                }
            ]
        )
        plan = mutations.build_plan(proposal, snapshot, STATUS_ISSUE)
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

    def test_build_status_comment_with_api_errors(self) -> None:
        proposal = _valid_proposal()
        plan = {"deferred": []}
        comment = mutations.build_status_comment(
            proposal,
            plan,
            [],
            "",
            api_errors=[
                "Candidate #42: main HEAD verification API error: network down"
            ],
        )
        self.assertIn("- API verification failures: 1", comment)
        self.assertIn("### API verification failures", comment)
        self.assertIn(
            "Candidate #42: main HEAD verification API error: network down", comment
        )

    def test_build_closure_comment_includes_all_links(self) -> None:
        comment = mutations.build_closure_comment(
            MAIN_SHA, "https://example/evidence", ["https://example/review"], "because"
        )
        self.assertIn(MAIN_SHA, comment)
        self.assertIn("Commit checks: https://example/evidence", comment)
        self.assertNotIn("Evidence report:", comment)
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

    def test_check_settled_cmd_passes_when_settled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            pulls_file = tmp / "pulls.json"
            runs_file = tmp / "runs.json"
            pulls_file.write_text("[]", encoding="utf-8")
            runs_file.write_text("[]", encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "check-settled",
                    "--issue",
                    "42",
                    "--replacement-issue",
                    "43",
                    "--pulls-file",
                    str(pulls_file),
                    "--runs-file",
                    str(runs_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_check_settled_cmd_fails_when_pr_linked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            pulls_file = tmp / "pulls.json"
            runs_file = tmp / "runs.json"
            pulls_file.write_text(
                json.dumps([{"head": {"ref": "agent/42-fix"}}]),
                encoding="utf-8",
            )
            runs_file.write_text("[]", encoding="utf-8")
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "check-settled",
                    "--issue",
                    "42",
                    "--pulls-file",
                    str(pulls_file),
                    "--runs-file",
                    str(runs_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("unsettled: open pull request linked to #42", result.stderr)

    def test_check_settled_cmd_fails_when_run_linked_to_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            pulls_file = tmp / "pulls.json"
            runs_file = tmp / "runs.json"
            pulls_file.write_text("[]", encoding="utf-8")
            runs_file.write_text(
                json.dumps(
                    {"workflow_runs": [{"id": 1, "head_branch": "agent/43-new"}]}
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "check-settled",
                    "--issue",
                    "42",
                    "--replacement-issue",
                    "43",
                    "--pulls-file",
                    str(pulls_file),
                    "--runs-file",
                    str(runs_file),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("unsettled: live workflow run linked to #43", result.stderr)


class CheckSettledStatusSnapshotPresenceTests(unittest.TestCase):
    def test_check_settled_fails_closed_when_pulls_is_none(self) -> None:
        diagnostic = mutations.check_settled_status({1}, None, [])
        self.assertIsNotNone(diagnostic)
        self.assertIn("open_pull_requests", diagnostic or "")

    def test_check_settled_fails_closed_when_runs_is_none(self) -> None:
        diagnostic = mutations.check_settled_status({1}, [], None)
        self.assertIsNotNone(diagnostic)
        self.assertIn("live_runs", diagnostic or "")

    def test_load_snapshot_distinguishes_missing_from_empty_snapshots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            snapshot = mutations.load_snapshot(tmp)
            self.assertIsNone(snapshot["open_pull_requests"])
            self.assertIsNone(snapshot["live_runs"])

            (tmp / "open-pull-requests.json").write_text("[]", encoding="utf-8")
            (tmp / "live-runs.json").write_text("[]", encoding="utf-8")
            snapshot_loaded = mutations.load_snapshot(tmp)
            self.assertEqual(snapshot_loaded["open_pull_requests"], [])
            self.assertEqual(snapshot_loaded["live_runs"], [])

    def test_load_snapshot_fails_closed_on_corrupted_pull_requests_and_runs(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            (tmp / "open-pull-requests.json").write_text("{corrupted", encoding="utf-8")
            (tmp / "live-runs.json").write_text("{corrupted", encoding="utf-8")
            snapshot = mutations.load_snapshot(tmp)
            self.assertIsNone(snapshot["open_pull_requests"])
            self.assertIsNone(snapshot["live_runs"])

    def test_load_snapshot_raises_on_corrupted_snapshot_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            (tmp / "snapshot.json").write_text("{corrupted", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                mutations.load_snapshot(tmp)

    def test_load_snapshot_raises_on_corrupted_open_issues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            (tmp / "open-issues.json").write_text("{corrupted", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                mutations.load_snapshot(tmp)

    def test_load_snapshot_raises_on_corrupted_evidence_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            (tmp / "evidence-report.json").write_text("{corrupted", encoding="utf-8")
            with self.assertRaises(json.JSONDecodeError):
                mutations.load_snapshot(tmp)

    def test_check_preconditions_fails_closed_when_pulls_is_none(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "update",
                    "issue": 42,
                    "title": "updated",
                    "coordination_label": "queued",
                    "requirements": ["REQ-AAA-00001"],
                    "dependencies": [],
                    "rationale": "new scope",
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
            open_pull_requests=None,
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "eligible for a queued-only rewrite" in e and "open_pull_requests" in e
                for e in errors
            )
        )

    def test_check_preconditions_fails_closed_when_runs_is_none(self) -> None:
        proposal = _valid_proposal(
            managed_issue_proposals=[
                {
                    "action": "update",
                    "issue": 42,
                    "title": "updated",
                    "coordination_label": "queued",
                    "requirements": ["REQ-AAA-00001"],
                    "dependencies": [],
                    "rationale": "new scope",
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
            live_runs=None,
        )
        errors = mutations.check_preconditions(proposal, snapshot, STATUS_ISSUE)
        self.assertTrue(
            any(
                "eligible for a queued-only rewrite" in e and "live_runs" in e
                for e in errors
            )
        )

    def test_build_plan_supersede_defers_when_pulls_is_none(self) -> None:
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
                },
                {
                    "number": 43,
                    "title": "replacement",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
            ],
            open_pull_requests=None,
        )
        plan = mutations.build_plan(proposal, snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertEqual(len(plan["deferred"]), 1)
        self.assertEqual(plan["deferred"][0]["issue"], 42)
        self.assertIn("open_pull_requests", plan["deferred"][0]["reason"])

    def test_build_plan_supersede_defers_when_runs_is_none(self) -> None:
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
                },
                {
                    "number": 43,
                    "title": "replacement",
                    "state": "open",
                    "labels": ["queued"],
                    "pull_request": False,
                },
            ],
            live_runs=None,
        )
        plan = mutations.build_plan(proposal, snapshot, STATUS_ISSUE)
        self.assertEqual(plan["closure_candidates"], [])
        self.assertEqual(len(plan["deferred"]), 1)
        self.assertEqual(plan["deferred"][0]["issue"], 42)
        self.assertIn("live_runs", plan["deferred"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
