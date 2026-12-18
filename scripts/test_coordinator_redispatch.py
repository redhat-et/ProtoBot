"""Tests for `scripts/coordinator_redispatch.py` (issue #1267).

Exercises the deterministic run-outcome classification, retry marker
persistence, and bounded re-dispatch/escalation decisions Architecture.md's
"Re-dispatch and escalation" section describes (REQ-COORD-00037 through
REQ-COORD-00043, REQ-COORD-00046), pure of any GitHub API access.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import coordinator_redispatch as redispatch
else:
    import coordinator_redispatch as redispatch

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "coordinator_redispatch.py"
TRUSTED_LOGIN = "fullsend-ai-coder[bot]"


def _complete_report(statuses: dict[str, str]) -> dict:
    return {
        "status": "complete",
        "requirements": [
            {"requirement_id": req_id, "status": status}
            for req_id, status in statuses.items()
        ],
    }


def _trusted_marker_comment(
    preflight: int = 0, no_pr: int = 0, last_run_id: str | None = "run-1"
) -> dict:
    return {
        "user": {"login": TRUSTED_LOGIN},
        "body": redispatch.render_marker(preflight, no_pr, last_run_id),
    }


def _ok_marker(preflight: int = 0, no_pr: int = 0) -> dict:
    return {
        "ok": True,
        "preflight_retry_count": preflight,
        "no_pr_retry_count": no_pr,
        "last_run_id": "run-1",
    }


class ClassifyRunOutcomeTests(unittest.TestCase):
    """REQ-COORD-00037, REQ-COORD-00038."""

    def test_failure_conclusion_classifies_failed_or_cancelled(self) -> None:
        self.assertEqual(
            redispatch.classify_run_outcome("failure", False, None, []),
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
        )

    def test_cancelled_conclusion_classifies_failed_or_cancelled(self) -> None:
        self.assertEqual(
            redispatch.classify_run_outcome("cancelled", True, None, []),
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
        )

    def test_timed_out_conclusion_classifies_failed_or_cancelled(self) -> None:
        self.assertEqual(
            redispatch.classify_run_outcome("timed_out", False, None, []),
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
        )

    def test_startup_failure_conclusion_classifies_failed_or_cancelled(self) -> None:
        self.assertEqual(
            redispatch.classify_run_outcome("startup_failure", True, None, []),
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
        )

    def test_success_with_linked_pull_request_takes_no_action(self) -> None:
        self.assertEqual(
            redispatch.classify_run_outcome("success", True, None, []),
            redispatch.OUTCOME_SUCCESS_WITH_PR,
        )

    def test_success_no_pr_with_untested_scoped_requirement(self) -> None:
        report = _complete_report({"REQ-X-00001": "untested"})
        self.assertEqual(
            redispatch.classify_run_outcome("success", False, report, ["REQ-X-00001"]),
            redispatch.OUTCOME_SUCCESS_NO_PR_UNTESTED,
        )

    def test_success_no_pr_with_no_untested_scoped_requirement(self) -> None:
        report = _complete_report({"REQ-X-00001": "passing"})
        self.assertEqual(
            redispatch.classify_run_outcome("success", False, report, ["REQ-X-00001"]),
            redispatch.OUTCOME_SUCCESS_NO_PR_TESTED,
        )

    def test_success_no_pr_ignores_an_unscoped_untested_requirement(self) -> None:
        # Fixture non-vacuity: a requirement untested elsewhere in the
        # report must not falsely trigger the untested bucket for an issue
        # that does not scope it.
        report = _complete_report(
            {"REQ-X-00001": "passing", "REQ-OTHER-00001": "untested"}
        )
        self.assertEqual(
            redispatch.classify_run_outcome("success", False, report, ["REQ-X-00001"]),
            redispatch.OUTCOME_SUCCESS_NO_PR_TESTED,
        )

    def test_success_no_pr_missing_report_is_unusable(self) -> None:
        self.assertEqual(
            redispatch.classify_run_outcome("success", False, None, ["REQ-X-00001"]),
            redispatch.OUTCOME_REPORT_UNUSABLE,
        )

    def test_success_no_pr_incomplete_report_is_unusable(self) -> None:
        self.assertEqual(
            redispatch.classify_run_outcome(
                "success", False, {"status": "incomplete"}, ["REQ-X-00001"]
            ),
            redispatch.OUTCOME_REPORT_UNUSABLE,
        )

    def test_success_no_pr_collection_error_report_is_unusable(self) -> None:
        report = {
            "status": "incomplete",
            "collection": {"status": "incomplete", "error": "infrastructure error"},
        }
        self.assertEqual(
            redispatch.classify_run_outcome("success", False, report, ["REQ-X-00001"]),
            redispatch.OUTCOME_REPORT_UNUSABLE,
        )

    def test_success_no_pr_requirements_null_is_unusable(self) -> None:
        report = {"status": "complete", "requirements": None}
        self.assertEqual(
            redispatch.classify_run_outcome("success", False, report, ["REQ-X-00001"]),
            redispatch.OUTCOME_REPORT_UNUSABLE,
        )

    def test_success_no_pr_requirements_non_list_is_unusable(self) -> None:
        for bad_requirements in (5, "garbage", {"REQ-X-00001": "untested"}):
            with self.subTest(bad_requirements=bad_requirements):
                report = {"status": "complete", "requirements": bad_requirements}
                self.assertEqual(
                    redispatch.classify_run_outcome(
                        "success", False, report, ["REQ-X-00001"]
                    ),
                    redispatch.OUTCOME_REPORT_UNUSABLE,
                )

    def test_success_no_pr_requirements_non_dict_entry_is_unusable(self) -> None:
        report = {"status": "complete", "requirements": ["not-a-dict"]}
        self.assertEqual(
            redispatch.classify_run_outcome("success", False, report, ["REQ-X-00001"]),
            redispatch.OUTCOME_REPORT_UNUSABLE,
        )

    def test_success_no_pr_requirements_unhashable_id_is_unusable(self) -> None:
        report = {
            "status": "complete",
            "requirements": [
                {"requirement_id": ["unhashable-list"], "status": "untested"}
            ],
        }
        self.assertEqual(
            redispatch.classify_run_outcome("success", False, report, ["REQ-X-00001"]),
            redispatch.OUTCOME_REPORT_UNUSABLE,
        )

    def test_success_no_pr_requirements_missing_key_is_unusable(self) -> None:
        report = {"status": "complete"}
        self.assertEqual(
            redispatch.classify_run_outcome("success", False, report, ["REQ-X-00001"]),
            redispatch.OUTCOME_REPORT_UNUSABLE,
        )

    def test_unrecognized_conclusion_raises(self) -> None:
        for conclusion in ("neutral", "stale", "action_required", "skipped"):
            with (
                self.subTest(conclusion=conclusion),
                self.assertRaises(redispatch.RedispatchError),
            ):
                redispatch.classify_run_outcome(conclusion, False, None, [])


class RetryMarkerTests(unittest.TestCase):
    """REQ-COORD-00042, REQ-COORD-00046."""

    def test_render_then_read_round_trips(self) -> None:
        body = redispatch.render_marker(1, 2, "run-7")
        comment = {"user": {"login": TRUSTED_LOGIN}, "body": body}
        result = redispatch.read_retry_marker([comment])
        self.assertEqual(
            result,
            {
                "ok": True,
                "preflight_retry_count": 1,
                "no_pr_retry_count": 2,
                "last_run_id": "run-7",
            },
        )

    def test_absent_marker_fails_closed(self) -> None:
        self.assertEqual(
            redispatch.read_retry_marker(
                [{"user": {"login": TRUSTED_LOGIN}, "body": "hi"}]
            ),
            {"ok": False, "reason": redispatch.MARKER_ABSENT},
        )

    def test_no_comments_at_all_is_absent(self) -> None:
        self.assertEqual(
            redispatch.read_retry_marker([]),
            {"ok": False, "reason": redispatch.MARKER_ABSENT},
        )

    def test_marker_from_untrusted_author_is_rejected(self) -> None:
        # Fixture non-vacuity: this comment is well-formed and would parse
        # cleanly if the author check were missing.
        body = redispatch.render_marker(0, 0, "run-1")
        comment = {"user": {"login": "some-random-user"}, "body": body}
        self.assertEqual(
            redispatch.read_retry_marker([comment]),
            {"ok": False, "reason": redispatch.MARKER_UNTRUSTED_AUTHOR},
        )

    def test_malformed_json_from_trusted_author_is_rejected(self) -> None:
        body = (
            redispatch.RETRY_MARKER_PREFIX
            + "{not json"
            + redispatch.RETRY_MARKER_SUFFIX
        )
        comment = {"user": {"login": TRUSTED_LOGIN}, "body": body}
        self.assertEqual(
            redispatch.read_retry_marker([comment]),
            {"ok": False, "reason": redispatch.MARKER_MALFORMED},
        )

    def test_marker_missing_a_required_key_is_malformed(self) -> None:
        payload = json.dumps({"preflight_retry_count": 0, "no_pr_retry_count": 0})
        body = redispatch.RETRY_MARKER_PREFIX + payload + redispatch.RETRY_MARKER_SUFFIX
        comment = {"user": {"login": TRUSTED_LOGIN}, "body": body}
        self.assertEqual(
            redispatch.read_retry_marker([comment]),
            {"ok": False, "reason": redispatch.MARKER_MALFORMED},
        )

    def _marker_with_counts(self, preflight: int, no_pr: int) -> dict:
        payload = json.dumps(
            {
                "preflight_retry_count": preflight,
                "no_pr_retry_count": no_pr,
                "last_run_id": "run-1",
            }
        )
        body = redispatch.RETRY_MARKER_PREFIX + payload + redispatch.RETRY_MARKER_SUFFIX
        return {"user": {"login": TRUSTED_LOGIN}, "body": body}

    def test_marker_with_bool_counts_is_malformed(self) -> None:
        # `True` is an int subclass in Python and must not pass for a count.
        for preflight, no_pr in ((True, 0), (0, False), (True, True)):
            with self.subTest(preflight=preflight, no_pr=no_pr):
                self.assertEqual(
                    redispatch.read_retry_marker(
                        [self._marker_with_counts(preflight, no_pr)]
                    ),
                    {"ok": False, "reason": redispatch.MARKER_MALFORMED},
                )

    def test_marker_with_negative_counts_is_malformed(self) -> None:
        for preflight, no_pr in ((-1, 0), (0, -1), (-1, -1)):
            with self.subTest(preflight=preflight, no_pr=no_pr):
                self.assertEqual(
                    redispatch.read_retry_marker(
                        [self._marker_with_counts(preflight, no_pr)]
                    ),
                    {"ok": False, "reason": redispatch.MARKER_MALFORMED},
                )

    def test_marker_with_float_counts_is_malformed(self) -> None:
        for preflight, no_pr in ((1.5, 0), (0, 2.0), (1.0, 2.0)):
            with self.subTest(preflight=preflight, no_pr=no_pr):
                self.assertEqual(
                    redispatch.read_retry_marker(
                        [self._marker_with_counts(preflight, no_pr)]
                    ),
                    {"ok": False, "reason": redispatch.MARKER_MALFORMED},
                )

    def test_marker_with_zero_counts_is_valid(self) -> None:
        self.assertEqual(
            redispatch.read_retry_marker([self._marker_with_counts(0, 0)]),
            {
                "ok": True,
                "preflight_retry_count": 0,
                "no_pr_retry_count": 0,
                "last_run_id": "run-1",
            },
        )

    def test_marker_with_large_counts_is_valid(self) -> None:
        self.assertEqual(
            redispatch.read_retry_marker([self._marker_with_counts(10**9, 10**9)]),
            {
                "ok": True,
                "preflight_retry_count": 10**9,
                "no_pr_retry_count": 10**9,
                "last_run_id": "run-1",
            },
        )

    def test_narrowed_trusted_login_set_is_honored(self) -> None:
        body = redispatch.render_marker(0, 0, "run-1")
        comment = {"user": {"login": "custom-bot"}, "body": body}
        self.assertEqual(
            redispatch.read_retry_marker([comment], frozenset({"custom-bot"})),
            {
                "ok": True,
                "preflight_retry_count": 0,
                "no_pr_retry_count": 0,
                "last_run_id": "run-1",
            },
        )


class ResetRetryCountsTests(unittest.TestCase):
    """REQ-COORD-00043."""

    def test_reset_zeroes_both_counts(self) -> None:
        self.assertEqual(
            redispatch.reset_retry_counts("run-9"),
            {
                "preflight_retry_count": 0,
                "no_pr_retry_count": 0,
                "last_run_id": "run-9",
            },
        )


class DecideRedispatchTests(unittest.TestCase):
    """REQ-COORD-00039, REQ-COORD-00040."""

    def test_failed_run_is_eligible_when_every_guard_clears(self) -> None:
        report = _complete_report({})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active", "ready-to-code"],
            _ok_marker(preflight=0),
            report,
            False,
            False,
            True,
            90,
        )
        self.assertTrue(decision["eligible"])
        self.assertEqual(decision["bucket"], "preflight")

    def test_failed_run_blocked_by_needs_human_label(self) -> None:
        # Fixture non-vacuity: every other guard clears, isolating the
        # blocking-label check.
        report = _complete_report({})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active", "needs-human"],
            _ok_marker(preflight=0),
            report,
            False,
            False,
            True,
            90,
        )
        self.assertFalse(decision["eligible"])
        self.assertIn("needs-human", decision["reason"])

    def test_failed_run_blocked_at_preflight_cap(self) -> None:
        report = _complete_report({})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active"],
            _ok_marker(preflight=redispatch.PREFLIGHT_RETRY_CAP),
            report,
            False,
            False,
            True,
            90,
        )
        self.assertFalse(decision["eligible"])
        self.assertEqual(decision["bucket"], "preflight")

    def test_failed_run_blocked_before_backoff_window_elapses(self) -> None:
        report = _complete_report({})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active"],
            _ok_marker(preflight=0),
            report,
            False,
            False,
            True,
            30,
        )
        self.assertFalse(decision["eligible"])

    def test_failed_run_blocked_when_minutes_since_previous_dispatch_is_none(
        self,
    ) -> None:
        report = _complete_report({})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active", "ready-to-code"],
            _ok_marker(preflight=0),
            report,
            False,
            False,
            True,
            None,
        )
        self.assertFalse(decision["eligible"])
        self.assertIn(
            f"fewer than {redispatch.REDISPATCH_BACKOFF_MINUTES} minutes have elapsed",
            decision["reason"],
        )

    def test_failed_run_blocked_while_a_run_is_live(self) -> None:
        # Fixture non-vacuity: isolates the live-run guard with every other
        # guard clear.
        report = _complete_report({})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active"],
            _ok_marker(preflight=0),
            report,
            True,
            False,
            True,
            90,
        )
        self.assertFalse(decision["eligible"])

    def test_failed_run_blocked_with_unreadable_marker(self) -> None:
        report = _complete_report({})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active"],
            {"ok": False, "reason": redispatch.MARKER_ABSENT},
            report,
            False,
            False,
            True,
            90,
        )
        self.assertFalse(decision["eligible"])

    def test_redispatch_blocked_when_marker_missing_ok(self) -> None:
        report = _complete_report({})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active", "ready-to-code"],
            {},
            report,
            False,
            False,
            True,
            90,
        )
        self.assertFalse(decision["eligible"])
        self.assertEqual(decision["reason"], "retry marker is unreadable")

    def test_no_pr_untested_run_is_eligible_and_names_requirements(self) -> None:
        report = _complete_report({"REQ-X-00001": "untested"})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_SUCCESS_NO_PR_UNTESTED,
            ["assignment-active", "ready-to-code"],
            _ok_marker(no_pr=0),
            report,
            False,
            False,
            True,
            90,
            scoped_requirement_ids=["REQ-X-00001"],
        )
        self.assertTrue(decision["eligible"])
        self.assertEqual(decision["bucket"], "no_pr")
        self.assertEqual(decision["untested_requirement_ids"], ["REQ-X-00001"])
        self.assertIn("REQ-X-00001", decision["comment"])
        self.assertIn("@req:", decision["comment"])

    def test_no_pr_untested_run_blocked_at_no_pr_cap(self) -> None:
        report = _complete_report({"REQ-X-00001": "untested"})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_SUCCESS_NO_PR_UNTESTED,
            ["assignment-active"],
            _ok_marker(no_pr=redispatch.NO_PR_RETRY_CAP),
            report,
            False,
            False,
            True,
            90,
            scoped_requirement_ids=["REQ-X-00001"],
        )
        self.assertFalse(decision["eligible"])
        self.assertEqual(decision["bucket"], "no_pr")

    def test_success_with_pr_never_redispatches(self) -> None:
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_SUCCESS_WITH_PR,
            [],
            _ok_marker(),
            _complete_report({}),
            False,
            False,
            True,
            90,
        )
        self.assertFalse(decision["eligible"])
        self.assertIsNone(decision["bucket"])

    def test_blocked_by_an_open_linked_pull_request(self) -> None:
        report = _complete_report({})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active"],
            _ok_marker(preflight=0),
            report,
            False,
            True,
            True,
            90,
        )
        self.assertFalse(decision["eligible"])

    def test_blocked_by_unsatisfied_dependencies(self) -> None:
        report = _complete_report({})
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active"],
            _ok_marker(preflight=0),
            report,
            False,
            False,
            False,
            90,
        )
        self.assertFalse(decision["eligible"])

    def test_blocked_by_an_incomplete_main_evidence_report(self) -> None:
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active"],
            _ok_marker(preflight=0),
            {"status": "incomplete"},
            False,
            False,
            True,
            90,
        )
        self.assertFalse(decision["eligible"])

    def test_blocked_by_a_failing_main_evidence_report(self) -> None:
        decision = redispatch.decide_redispatch(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active"],
            _ok_marker(preflight=0),
            _complete_report({"REQ-OTHER-00001": "failing"}),
            False,
            False,
            True,
            90,
        )
        self.assertFalse(decision["eligible"])


class DecideEscalationTests(unittest.TestCase):
    """REQ-COORD-00041, REQ-COORD-00046."""

    def test_escalates_when_preflight_cap_is_reached(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active", "ready-to-code"],
            _ok_marker(preflight=redispatch.PREFLIGHT_RETRY_CAP),
        )
        self.assertTrue(decision["escalate"])
        self.assertEqual(decision["apply_label"], redispatch.NEEDS_HUMAN_LABEL)
        self.assertEqual(decision["remove_label"], "ready-to-code")

    def test_does_not_escalate_below_cap(self) -> None:
        # Fixture non-vacuity: same shape as the cap-reached case except the
        # count, isolating the cap comparison.
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active", "ready-to-code"],
            _ok_marker(preflight=redispatch.PREFLIGHT_RETRY_CAP - 1),
        )
        self.assertFalse(decision["escalate"])
        self.assertIsNone(decision["apply_label"])

    def test_escalates_when_no_pr_cap_is_reached(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_SUCCESS_NO_PR_UNTESTED,
            ["assignment-active", "ready-to-code"],
            _ok_marker(no_pr=redispatch.NO_PR_RETRY_CAP),
            untested_requirement_ids=["REQ-COORD-00099"],
        )
        self.assertTrue(decision["escalate"])
        self.assertIn("REQ-COORD-00099", decision["comment"])
        self.assertIn("retry count (2) has reached its cap (2)", decision["comment"])

    def test_escalates_when_no_pr_cap_is_reached_with_evidence_report(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_SUCCESS_NO_PR_UNTESTED,
            ["assignment-active", "ready-to-code"],
            _ok_marker(no_pr=redispatch.NO_PR_RETRY_CAP),
            evidence_report=_complete_report({"REQ-COORD-00099": "untested"}),
            scoped_requirement_ids=["REQ-COORD-00099"],
        )
        self.assertTrue(decision["escalate"])
        self.assertIn("REQ-COORD-00099", decision["comment"])

    def test_escalates_when_marker_missing_ok(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active", "ready-to-code"],
            {},
        )
        self.assertTrue(decision["escalate"])
        self.assertEqual(decision["apply_label"], redispatch.NEEDS_HUMAN_LABEL)
        self.assertEqual(decision["reason"], "retry marker is unreadable")
        self.assertIn("unreadable", decision["comment"])

    def test_does_not_escalate_when_already_needs_human(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active", "needs-human"],
            _ok_marker(preflight=redispatch.PREFLIGHT_RETRY_CAP),
        )
        self.assertFalse(decision["escalate"])

    def test_escalates_on_absent_marker(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active", "ready-to-code"],
            {"ok": False, "reason": redispatch.MARKER_ABSENT},
        )
        self.assertTrue(decision["escalate"])
        self.assertEqual(decision["apply_label"], redispatch.NEEDS_HUMAN_LABEL)
        self.assertIn("unreadable", decision["comment"])

    def test_escalates_on_malformed_marker(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active"],
            {"ok": False, "reason": redispatch.MARKER_MALFORMED},
        )
        self.assertTrue(decision["escalate"])

    def test_escalates_on_untrusted_author_marker(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active"],
            {"ok": False, "reason": redispatch.MARKER_UNTRUSTED_AUTHOR},
        )
        self.assertTrue(decision["escalate"])

    def test_unreadable_marker_does_not_escalate_when_already_needs_human(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_FAILED_OR_CANCELLED,
            ["assignment-active", "needs-human"],
            {"ok": False, "reason": redispatch.MARKER_ABSENT},
        )
        self.assertFalse(decision["escalate"])

    def test_unreadable_marker_escalates_when_issue_has_blocking_coordination_label(
        self,
    ) -> None:
        for label in ("queued", "needs-replan", "superseded"):
            with self.subTest(label=label):
                decision = redispatch.decide_escalation(
                    redispatch.OUTCOME_FAILED_OR_CANCELLED,
                    ["assignment-active", label],
                    {"ok": False, "reason": redispatch.MARKER_ABSENT},
                )
                self.assertTrue(decision["escalate"])
                self.assertEqual(decision["apply_label"], redispatch.NEEDS_HUMAN_LABEL)
                self.assertEqual(decision["remove_label"], label)

    def test_success_with_pr_never_escalates(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_SUCCESS_WITH_PR, ["assignment-active"], _ok_marker()
        )
        self.assertFalse(decision["escalate"])

    def test_unusable_report_never_escalates_even_with_unreadable_marker(self) -> None:
        for reason in (
            redispatch.MARKER_ABSENT,
            redispatch.MARKER_MALFORMED,
            redispatch.MARKER_UNTRUSTED_AUTHOR,
        ):
            with self.subTest(reason=reason):
                decision = redispatch.decide_escalation(
                    redispatch.OUTCOME_REPORT_UNUSABLE,
                    ["assignment-active", "ready-to-code"],
                    {"ok": False, "reason": reason},
                )
                self.assertFalse(decision["escalate"])
                self.assertIsNone(decision["apply_label"])

    def test_unusable_report_does_not_escalate_when_marker_missing_ok(self) -> None:
        decision = redispatch.decide_escalation(
            redispatch.OUTCOME_REPORT_UNUSABLE,
            ["assignment-active", "ready-to-code"],
            {},
        )
        self.assertFalse(decision["escalate"])
        self.assertIsNone(decision["apply_label"])


class CLITests(unittest.TestCase):
    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_classify_cli(self) -> None:
        result = self._run("classify", "--conclusion", "failure")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {"outcome": redispatch.OUTCOME_FAILED_OR_CANCELLED},
        )

    def test_render_marker_cli(self) -> None:
        result = self._run(
            "render-marker",
            "--preflight-retry-count",
            "1",
            "--no-pr-retry-count",
            "2",
            "--last-run-id",
            "run-5",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(redispatch.RETRY_MARKER_PREFIX, result.stdout)

    def test_reset_marker_cli(self) -> None:
        result = self._run("reset-marker", "--last-run-id", "run-6")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "preflight_retry_count": 0,
                "no_pr_retry_count": 0,
                "last_run_id": "run-6",
            },
        )

    def test_read_marker_cli(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump([_trusted_marker_comment(1, 0)], handle)
            path = Path(handle.name)
        try:
            result = self._run("read-marker", "--comments-file", str(path))
            self.assertEqual(result.returncode, 0, result.stderr)
            parsed = json.loads(result.stdout)
            self.assertTrue(parsed["ok"])
            self.assertEqual(parsed["preflight_retry_count"], 1)
        finally:
            path.unlink()

    def test_evaluate_cli_end_to_end(self) -> None:
        payload = {
            "conclusion": "success",
            "linked_pull_request": False,
            "evidence_report": _complete_report({"REQ-X-00001": "untested"}),
            "scoped_requirement_ids": ["REQ-X-00001"],
            "labels": ["assignment-active", "ready-to-code"],
            "marker_comments": [_trusted_marker_comment(0, 0)],
            "run_is_live": False,
            "open_pull_request_linked": False,
            "dependencies_satisfied": True,
            "minutes_since_previous_dispatch": 90,
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(payload, handle)
            path = Path(handle.name)
        try:
            result = self._run("evaluate", "--input", str(path))
            self.assertEqual(result.returncode, 0, result.stderr)
            parsed = json.loads(result.stdout)
            self.assertEqual(
                parsed["outcome"], redispatch.OUTCOME_SUCCESS_NO_PR_UNTESTED
            )
            self.assertTrue(parsed["redispatch"]["eligible"])
            self.assertFalse(parsed["escalation"]["escalate"])
        finally:
            path.unlink()

    def test_evaluate_cli_guards_default_closed(self) -> None:
        payload = {
            "conclusion": "failure",
            "labels": ["assignment-active", "ready-to-code"],
            "marker_comments": [_trusted_marker_comment(0, 0)],
            "evidence_report": _complete_report({}),
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(payload, handle)
            path = Path(handle.name)
        try:
            result = self._run("evaluate", "--input", str(path))
            self.assertEqual(result.returncode, 0, result.stderr)
            parsed = json.loads(result.stdout)
            self.assertFalse(parsed["redispatch"]["eligible"])
            self.assertIn("live", parsed["redispatch"]["reason"])
        finally:
            path.unlink()

    def test_evaluate_cli_malformed_json_exits_cleanly(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write("{not valid json")
            path = Path(handle.name)
        try:
            result = self._run("evaluate", "--input", str(path))
            self.assertEqual(result.returncode, 1)
            self.assertIn("could not parse input JSON", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        finally:
            path.unlink()

    def test_read_marker_cli_malformed_json_exits_cleanly(self) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            handle.write("{not valid json")
            path = Path(handle.name)
        try:
            result = self._run("read-marker", "--comments-file", str(path))
            self.assertEqual(result.returncode, 1)
            self.assertIn("could not parse comments JSON", result.stderr)
            self.assertNotIn("Traceback", result.stderr)
        finally:
            path.unlink()


if __name__ == "__main__":
    unittest.main()
