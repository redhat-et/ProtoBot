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


def _environ(profile: str, **needs: str) -> dict[str, str]:
    return {
        "PROFILE": profile,
        "REF": "refs/pull/1/merge",
        "DEFAULT_BRANCH": "main",
        "NEEDS_JSON": _needs(**needs),
    }


def _evaluate(environ: dict[str, str]) -> tuple[int, str]:
    stdout = io.StringIO()
    return aggregate.evaluate(environ, stdout=stdout), stdout.getvalue()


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
        self.assertIn("::error::", stdout)
        self.assertIn("validator was skipped", stdout)

    def test_specification_profile_rejects_skipped_scm_or_wms(self) -> None:
        for job in ("scm", "wms"):
            with self.subTest(job=job):
                skipped = {name: "skipped" for name in aggregate.IMPLEMENTATION_ONLY}
                skipped[job] = "skipped"
                code, stdout = _evaluate(_environ("specification", **skipped))

                self.assertEqual(1, code)
                self.assertIn("::error::", stdout)
                self.assertIn(f"{job} was skipped", stdout)

    def test_implementation_profile_requires_all_jobs(self) -> None:
        code, stdout = _evaluate(_environ("implementation"))

        self.assertEqual(0, code)
        self.assertIn("ALL REQUIRED JOBS PASSED", stdout)

    def test_implementation_profile_rejects_a_failure(self) -> None:
        code, stdout = _evaluate(_environ("implementation", scm="failure"))

        self.assertEqual(1, code)
        self.assertIn("::error::", stdout)
        self.assertIn("scm was failure", stdout)

    def test_default_branch_rejects_a_skipped_implementation_job(self) -> None:
        environ = _environ("specification", evidence="skipped")
        environ["REF"] = "refs/heads/main"
        code, stdout = _evaluate(environ)

        self.assertEqual(1, code)
        self.assertIn("evidence was skipped", stdout)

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
        code, stdout = _evaluate(_environ("implementation", wms="cancelled"))

        self.assertEqual(1, code)
        self.assertIn("wms was cancelled", stdout)


if __name__ == "__main__":
    unittest.main()
