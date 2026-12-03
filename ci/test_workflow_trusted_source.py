#!/usr/bin/env python3
"""Check the ``ci-success`` job evaluates the aggregate from a trusted source.

This test runs only in the CI pre-commit configuration, where PyYAML is
installed. It reads ``.github/workflows/ci-workflow.yaml`` and asserts
the ``ci-success`` job checks out the trusted comparison base (never
the pull request) into a separate ``trusted`` path, fails closed when
the trusted revision is empty, and runs the aggregate from that
trusted checkout.
"""

from __future__ import annotations

import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci-workflow.yaml"


class WorkflowTrustedSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.text)
        cls.job = cls.workflow["jobs"]["ci-success"]
        cls.steps = cls.job["steps"]

    def _checkouts(self) -> list[dict]:
        return [
            step
            for step in self.steps
            if str(step.get("uses", "")).startswith("actions/checkout@")
        ]

    def test_ci_success_has_exactly_one_checkout_step(self) -> None:
        self.assertEqual(1, len(self._checkouts()))

    def test_checkout_uses_the_trusted_revision_in_a_trusted_path(self) -> None:
        (checkout,) = self._checkouts()
        with_block = checkout.get("with", {})
        self.assertEqual("${{ env.TRUSTED_SHA }}", with_block.get("ref"))
        self.assertEqual("trusted", with_block.get("path"))
        self.assertEqual(False, with_block.get("persist-credentials"))

    def test_trusted_sha_names_only_base_sources(self) -> None:
        trusted_sha = self.job.get("env", {}).get("TRUSTED_SHA", "")
        for source in (
            "github.event.pull_request.base.sha",
            "github.event.merge_group.base_sha",
            "inputs.base_sha",
            "github.sha",
        ):
            with self.subTest(source=source):
                self.assertIn(source, trusted_sha)
        for head_source in (
            "github.event.pull_request.head",
            "github.head_ref",
        ):
            with self.subTest(head_source=head_source):
                self.assertNotIn(head_source, trusted_sha)

    def test_aggregate_step_runs_from_the_trusted_checkout(self) -> None:
        aggregate_steps = [
            step
            for step in self.steps
            if "make -f ci/Makefile aggregate" in str(step.get("run", ""))
        ]
        self.assertEqual(1, len(aggregate_steps))
        self.assertEqual("trusted", aggregate_steps[0].get("working-directory"))

    def test_a_guard_step_fails_closed_on_an_empty_trusted_sha(self) -> None:
        guards = [
            step
            for step in self.steps
            if '-z "$TRUSTED_SHA"' in str(step.get("run", ""))
        ]
        self.assertTrue(guards, "a guard step must reject an empty TRUSTED_SHA")
        for guard in guards:
            run = str(guard.get("run", ""))
            self.assertIn("::error::", run)
            self.assertIn("exit 1", run)


if __name__ == "__main__":
    unittest.main()
