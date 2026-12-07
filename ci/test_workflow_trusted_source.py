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

import os
import subprocess
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci-workflow.yaml"

# Every event declared under `on:` in ci-workflow.yaml must resolve to
# one of these tokens in TRUSTED_SHA. Without this mapping, a new
# trigger (e.g. `schedule`) is accepted by the workflow parser but
# falls through to the empty-string default, so the guard step only
# fails at CI runtime instead of at author time (issue #770).
TRIGGER_TRUSTED_SHA_TOKENS = {
    "push": "(github.event_name == 'push' && github.sha)",
    "pull_request": "github.event.pull_request.base.sha",
    "merge_group": "github.event.merge_group.base_sha",
    "workflow_dispatch": "inputs.base_sha",
}

# The trusted-revision expression must prefer the comparison base over
# the pushed commit, and must fall back to the empty string (which the
# guard step rejects) instead of to a pull-request head source.
# Derived from TRIGGER_TRUSTED_SHA_TOKENS so the expected token
# literals have a single source of truth (issue #797).
EXPECTED_TRUSTED_SHA_TOKENS = [
    TRIGGER_TRUSTED_SHA_TOKENS["pull_request"],
    TRIGGER_TRUSTED_SHA_TOKENS["merge_group"],
    TRIGGER_TRUSTED_SHA_TOKENS["workflow_dispatch"],
    TRIGGER_TRUSTED_SHA_TOKENS["push"],
    "''",
]


def _trusted_sha_tokens(expression: str) -> list[str]:
    """Split a ``${{ ... }}`` expression into its ordered ``||`` tokens."""
    expr = expression.strip()
    if expr.startswith("${{") and expr.endswith("}}"):
        expr = expr[3:-2].strip()
    return [token.strip() for token in expr.split("||")]


class WorkflowTrustedSourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        cls.job = cls.workflow["jobs"]["ci-success"]
        cls.steps = cls.job["steps"]

    def _trusted_sha(self) -> str:
        return str(self.job.get("env", {}).get("TRUSTED_SHA", ""))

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

    def _guard_script(self) -> str:
        guards = [
            step
            for step in self.steps
            if '-z "$TRUSTED_SHA"' in str(step.get("run", ""))
        ]
        self.assertTrue(guards, "a guard step must reject an empty TRUSTED_SHA")
        return str(guards[0].get("run", ""))

    def _assert_trusted_sha_order(self, expression: str) -> None:
        self.assertEqual(EXPECTED_TRUSTED_SHA_TOKENS, _trusted_sha_tokens(expression))

    def test_trusted_sha_is_the_expected_ordered_expression(self) -> None:
        self._assert_trusted_sha_order(self._trusted_sha())

    def test_ordered_token_assertion_rejects_a_reordered_expression(self) -> None:
        reordered = (
            "${{ github.sha || github.event.pull_request.base.sha"
            " || github.event.merge_group.base_sha || inputs.base_sha || '' }}"
        )
        with self.assertRaises(AssertionError):
            self._assert_trusted_sha_order(reordered)

    def test_every_workflow_trigger_has_a_trusted_sha_token(self) -> None:
        """Every `on:` trigger must resolve to a token in TRUSTED_SHA.

        PyYAML (YAML 1.1) parses the bare `on:` mapping key as the
        boolean `True`, not the string `"on"`; `self.workflow["on"]`
        raises `KeyError`. Quoting `"on":` in the workflow file makes
        PyYAML resolve the string key instead, so fall back to it
        rather than raising.
        """
        triggers = self.workflow.get(True) or self.workflow.get("on")
        self.assertIsInstance(
            triggers, dict, "Workflow 'on:' trigger configuration must be a mapping"
        )
        tokens = _trusted_sha_tokens(self._trusted_sha())
        for trigger in triggers:
            with self.subTest(trigger=trigger):
                self.assertIn(
                    trigger,
                    TRIGGER_TRUSTED_SHA_TOKENS,
                    f"Workflow trigger {trigger!r} has no documented "
                    "TRUSTED_SHA token mapping; add one to "
                    "TRIGGER_TRUSTED_SHA_TOKENS and align TRUSTED_SHA in "
                    "ci-workflow.yaml",
                )
                self.assertIn(
                    TRIGGER_TRUSTED_SHA_TOKENS[trigger],
                    tokens,
                    f"TRUSTED_SHA does not contain the expected token for "
                    f"trigger {trigger!r}",
                )

    def test_trusted_sha_names_no_head_source(self) -> None:
        trusted_sha = self._trusted_sha()
        for head_source in (
            "github.event.pull_request.head",
            "github.head_ref",
        ):
            with self.subTest(head_source=head_source):
                self.assertNotIn(head_source, trusted_sha)

    def test_guard_step_precedes_the_checkout_step(self) -> None:
        guard_index = next(
            index
            for index, step in enumerate(self.steps)
            if '-z "$TRUSTED_SHA"' in str(step.get("run", ""))
        )
        checkout_index = next(
            index
            for index, step in enumerate(self.steps)
            if str(step.get("uses", "")).startswith("actions/checkout@")
        )
        self.assertLess(guard_index, checkout_index)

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

    def _run_guard(self, trusted_sha: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["TRUSTED_SHA"] = trusted_sha
        return subprocess.run(
            ["bash", "-c", self._guard_script()],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_guard_step_fails_closed_when_trusted_sha_is_empty(self) -> None:
        result = self._run_guard("")

        self.assertNotEqual(0, result.returncode)
        output = result.stdout + result.stderr
        self.assertIn("::error::", output)
        self.assertIn("TRUSTED_SHA is empty", output)

    def test_guard_step_passes_with_a_full_sha(self) -> None:
        result = self._run_guard("a" * 40)

        self.assertEqual(0, result.returncode)


if __name__ == "__main__":
    unittest.main()
