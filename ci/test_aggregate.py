#!/usr/bin/env python3
"""Unit tests for ``ci/aggregate.py``."""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path

CI_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(CI_DIR))

import aggregate


def _needs(**overrides: str) -> str:
    """Return a NEEDS_JSON document with every job defaulting to success."""
    results = {job: "success" for job in aggregate.ALL_JOBS}
    results.update(overrides)
    return json.dumps({job: {"result": result} for job, result in results.items()})


def _needs_with_extra(extra: dict[str, object], **overrides: str) -> str:
    """Return a NEEDS_JSON document with extra unrecognized members."""
    document = json.loads(_needs(**overrides))
    document.update(extra)
    return json.dumps(document)


def _environ(profile: str, **needs: str) -> dict[str, str]:
    return {
        "PROFILE": profile,
        "REF": "refs/pull/1/merge",
        "DEFAULT_BRANCH": "main",
        "EVENT_NAME": "pull_request",
        "BEFORE": "",
        "NEEDS_JSON": _needs(**needs),
    }


def _evaluate(environ: dict[str, str]) -> tuple[int, str]:
    stdout = io.StringIO()
    return aggregate.evaluate(environ, stdout=stdout), stdout.getvalue()


def _error_lines(stdout: str) -> list[str]:
    """Return all lines starting with ::error:: from evaluator stdout."""
    return [line for line in stdout.splitlines() if line.startswith("::error::")]


class AggregateTests(unittest.TestCase):
    def test_specification_profile_allows_expected_skips(self) -> None:
        skipped = {job: "skipped" for job in aggregate.IMPLEMENTATION_ONLY}
        code, stdout = _evaluate(_environ("specification", **skipped))

        self.assertEqual(0, code)
        self.assertIn("ALL REQUIRED JOBS PASSED", stdout)
        self.assertIn("evidence: skipped (expected)", stdout)

    def test_specification_profile_rejects_a_required_skip(self) -> None:
        skipped = {job: "skipped" for job in aggregate.IMPLEMENTATION_ONLY}
        skipped["validator"] = "skipped"
        code, stdout = _evaluate(_environ("specification", **skipped))

        self.assertEqual(1, code)
        self.assertEqual(["::error::validator was skipped"], _error_lines(stdout))

    def test_specification_profile_rejects_a_skipped_non_closing(self) -> None:
        skipped = {name: "skipped" for name in aggregate.IMPLEMENTATION_ONLY}
        skipped["non-closing"] = "skipped"
        code, stdout = _evaluate(_environ("specification", **skipped))

        self.assertEqual(1, code)
        self.assertEqual(["::error::non-closing was skipped"], _error_lines(stdout))

    def test_implementation_profile_requires_all_jobs(self) -> None:
        code, stdout = _evaluate(_environ("implementation"))

        self.assertEqual(0, code)
        self.assertIn("ALL REQUIRED JOBS PASSED", stdout)

    def test_implementation_profile_rejects_a_failure(self) -> None:
        code, stdout = _evaluate(
            _environ("implementation", **{"non-closing": "failure"})
        )

        self.assertEqual(1, code)
        self.assertEqual(["::error::non-closing was failure"], _error_lines(stdout))

    def test_tag_push_allows_skipped_split_gate(self) -> None:
        environ = _environ("", **{"split-gate": "skipped"})
        environ["REF"] = "refs/tags/v1.0.0"
        environ["EVENT_NAME"] = "push"
        code, stdout = _evaluate(environ)

        self.assertEqual(0, code)
        self.assertIn("ALL REQUIRED JOBS PASSED", stdout)
        self.assertIn("split-gate: skipped (expected)", stdout)
        self.assertNotIn("pre-commit: skipped", stdout)
        self.assertNotIn("validator: skipped", stdout)

    def test_tag_push_expected_skips_are_split_gate_only(self) -> None:
        skips = aggregate.expected_skips(
            profile="",
            ref="refs/tags/v1.0.0",
            default_branch="main",
            event="push",
        )

        self.assertEqual({"split-gate"}, skips)

    def test_tag_push_rejects_a_skipped_pre_commit_or_validator(self) -> None:
        for job in ("pre-commit", "validator"):
            with self.subTest(job=job):
                environ = _environ("", **{"split-gate": "skipped", job: "skipped"})
                environ["REF"] = "refs/tags/v1.0.0"
                environ["EVENT_NAME"] = "push"
                code, stdout = _evaluate(environ)

                self.assertEqual(1, code)
                self.assertEqual([f"::error::{job} was skipped"], _error_lines(stdout))
                self.assertIn("split-gate: skipped (expected)", stdout)

    def test_workflow_dispatch_on_tag_rejects_skipped_gate_jobs(self) -> None:
        gate_skips = {job: "skipped" for job in aggregate.GATE_JOBS}
        environ = _environ("implementation", **gate_skips)
        environ["REF"] = "refs/tags/v1.0.0"
        environ["EVENT_NAME"] = "workflow_dispatch"
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(
            [
                (
                    "::error::pre-commit was skipped; "
                    "validator was skipped; "
                    "split-gate was skipped"
                )
            ],
            _error_lines(stdout),
        )

    def test_new_non_default_branch_push_allows_skipped_gate_jobs(self) -> None:
        gate_skips = {job: "skipped" for job in aggregate.GATE_JOBS}
        environ = _environ("", **gate_skips)
        environ["REF"] = "refs/heads/feature"
        environ["EVENT_NAME"] = "push"
        environ["BEFORE"] = aggregate.ZERO_SHA
        code, stdout = _evaluate(environ)

        self.assertEqual(0, code)
        self.assertIn("ALL REQUIRED JOBS PASSED", stdout)
        self.assertIn("split-gate: skipped (expected)", stdout)

    def test_initial_default_branch_push_rejects_skipped_gate_jobs(self) -> None:
        gate_skips = {job: "skipped" for job in aggregate.GATE_JOBS}
        environ = _environ("", **gate_skips)
        environ["REF"] = "refs/heads/main"
        environ["EVENT_NAME"] = "push"
        environ["BEFORE"] = aggregate.ZERO_SHA
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(
            [
                (
                    "::error::pre-commit was skipped; "
                    "validator was skipped; "
                    "split-gate was skipped"
                )
            ],
            _error_lines(stdout),
        )

    def test_tag_push_rejects_a_skipped_build_job(self) -> None:
        skips = {"split-gate": "skipped", "evidence": "skipped"}
        environ = _environ("", **skips)
        environ["REF"] = "refs/tags/v1.0.0"
        environ["EVENT_NAME"] = "push"
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(["::error::evidence was skipped"], _error_lines(stdout))

    def test_tag_push_rejects_a_failed_gate_job(self) -> None:
        environ = _environ("", **{"split-gate": "failure"})
        environ["REF"] = "refs/tags/v1.0.0"
        environ["EVENT_NAME"] = "push"
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(["::error::split-gate was failure"], _error_lines(stdout))

    def test_default_branch_rejects_a_skipped_implementation_job(self) -> None:
        environ = _environ("specification", evidence="skipped")
        environ["REF"] = "refs/heads/main"
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(["::error::evidence was skipped"], _error_lines(stdout))

    def test_unknown_or_missing_profile_is_an_error(self) -> None:
        for profile in ("", "other"):
            with (
                self.subTest(profile=profile),
                self.assertRaises(aggregate.AggregateError),
            ):
                _evaluate(_environ(profile))

    def test_malformed_needs_json_is_an_error(self) -> None:
        for raw in ("", "{", "[]", '"text"'):
            with self.subTest(raw=raw):
                environ = _environ("implementation")
                environ["NEEDS_JSON"] = raw
                with self.assertRaises(aggregate.AggregateError):
                    _evaluate(environ)

    def test_required_job_missing_from_needs_json_is_an_error(self) -> None:
        document = json.loads(_needs())
        del document["validator"]
        environ = _environ("implementation")
        environ["NEEDS_JSON"] = json.dumps(document)
        with self.assertRaises(aggregate.AggregateError):
            _evaluate(environ)

    def test_cancelled_job_is_rejected(self) -> None:
        code, stdout = _evaluate(
            _environ("implementation", **{"gate-rehearsal": "cancelled"})
        )

        self.assertEqual(1, code)
        self.assertEqual(
            ["::error::gate-rehearsal was cancelled"], _error_lines(stdout)
        )

    def test_unrecognized_member_failure_fails_and_is_named(self) -> None:
        environ = _environ("implementation")
        environ["NEEDS_JSON"] = _needs_with_extra({"newcomer": {"result": "failure"}})
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(
            ["::error::newcomer was failure (not in trusted membership)"],
            _error_lines(stdout),
        )

    def test_unrecognized_member_cancelled_fails_and_is_named(self) -> None:
        environ = _environ("implementation")
        environ["NEEDS_JSON"] = _needs_with_extra({"newcomer": {"result": "cancelled"}})
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(
            ["::error::newcomer was cancelled (not in trusted membership)"],
            _error_lines(stdout),
        )

    def test_unrecognized_member_success_is_accepted(self) -> None:
        environ = _environ("implementation")
        environ["NEEDS_JSON"] = _needs_with_extra({"newcomer": {"result": "success"}})
        code, stdout = _evaluate(environ)

        self.assertEqual(0, code)
        self.assertIn("newcomer: success (not in trusted membership)", stdout)
        self.assertIn("ALL REQUIRED JOBS PASSED", stdout)

    def test_unrecognized_member_skipped_is_rejected_in_specification(self) -> None:
        environ = _environ("specification")
        environ["NEEDS_JSON"] = _needs_with_extra({"newcomer": {"result": "skipped"}})
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(
            ["::error::newcomer was skipped (not in trusted membership)"],
            _error_lines(stdout),
        )

    def test_unrecognized_member_skipped_is_rejected_in_implementation(self) -> None:
        environ = _environ("implementation")
        environ["NEEDS_JSON"] = _needs_with_extra({"newcomer": {"result": "skipped"}})
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(
            ["::error::newcomer was skipped (not in trusted membership)"],
            _error_lines(stdout),
        )

    def test_unrecognized_member_skipped_is_rejected_for_a_tag_push(self) -> None:
        environ = _environ("")
        environ["REF"] = "refs/tags/v1.0.0"
        environ["EVENT_NAME"] = "push"
        environ["NEEDS_JSON"] = _needs_with_extra({"newcomer": {"result": "skipped"}})
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(
            ["::error::newcomer was skipped (not in trusted membership)"],
            _error_lines(stdout),
        )

    def test_unrecognized_member_skipped_is_rejected_on_the_default_branch(
        self,
    ) -> None:
        environ = _environ("specification")
        environ["REF"] = "refs/heads/main"
        environ["NEEDS_JSON"] = _needs_with_extra({"newcomer": {"result": "skipped"}})
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(
            ["::error::newcomer was skipped (not in trusted membership)"],
            _error_lines(stdout),
        )

    def test_unrecognized_member_without_a_string_result_is_an_error(self) -> None:
        for extra in (
            {"newcomer": {"result": 3}},
            {"newcomer": {}},
            {"newcomer": "success"},
        ):
            with self.subTest(extra=extra):
                environ = _environ("implementation")
                environ["NEEDS_JSON"] = _needs_with_extra(extra)
                with self.assertRaises(aggregate.AggregateError):
                    _evaluate(environ)

    def test_multiple_unrecognized_members_all_succeed(self) -> None:
        environ = _environ("implementation")
        environ["NEEDS_JSON"] = _needs_with_extra(
            {
                "job-b": {"result": "success"},
                "job-a": {"result": "success"},
            }
        )
        code, stdout = _evaluate(environ)

        self.assertEqual(0, code)
        self.assertIn("ALL REQUIRED JOBS PASSED", stdout)
        self.assertIn("job-a: success (not in trusted membership)", stdout)
        self.assertIn("job-b: success (not in trusted membership)", stdout)

    def test_multiple_unrecognized_members_mixed_results(self) -> None:
        environ = _environ("implementation")
        environ["NEEDS_JSON"] = _needs_with_extra(
            {
                "job-a": {"result": "success"},
                "job-b": {"result": "failure"},
            }
        )
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertIn("job-a: success (not in trusted membership)", stdout)
        self.assertEqual(
            ["::error::job-b was failure (not in trusted membership)"],
            _error_lines(stdout),
        )

    def test_multiple_unrecognized_members_all_failing(self) -> None:
        environ = _environ("implementation")
        environ["NEEDS_JSON"] = _needs_with_extra(
            {
                "job-b": {"result": "failure"},
                "job-a": {"result": "cancelled"},
            }
        )
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertEqual(
            [
                (
                    "::error::job-a was cancelled (not in trusted membership); "
                    "job-b was failure (not in trusted membership)"
                )
            ],
            _error_lines(stdout),
        )


if __name__ == "__main__":
    unittest.main()
