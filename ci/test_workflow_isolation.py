#!/usr/bin/env python3
"""Check the credential and permissions isolation of the CI workflow.

This test runs only in the CI pre-commit configuration, where PyYAML is
installed. It reads ``.github/workflows/ci-workflow.yaml`` and asserts
the workflow keeps read-only repository permissions, persists no
checkout credentials, and exposes no token or secret to the test and
evidence jobs.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci-workflow.yaml"


class WorkflowIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.workflow = yaml.safe_load(cls.text)
        cls.jobs = cls.workflow["jobs"]

    def _steps(self):
        for job_id, job in self.jobs.items():
            for step in job.get("steps", []):
                yield job_id, step

    def _job_text(self, job_id: str) -> str:
        return json.dumps(self.jobs[job_id])

    def test_top_level_permissions_are_read_only(self) -> None:
        self.assertEqual({"contents": "read"}, self.workflow["permissions"])

    def test_no_secret_reference_in_the_workflow(self) -> None:
        self.assertNotIn("secrets.", self.text)

    def test_every_checkout_disables_persisted_credentials(self) -> None:
        checkouts = [
            (job_id, step)
            for job_id, step in self._steps()
            if str(step.get("uses", "")).startswith("actions/checkout@")
        ]
        self.assertTrue(checkouts, "the workflow must check out the repository")
        for job_id, step in checkouts:
            with self.subTest(job=job_id):
                self.assertEqual(
                    False,
                    step.get("with", {}).get("persist-credentials"),
                    "checkout must set persist-credentials: false",
                )

    def test_only_the_pre_commit_job_receives_gh_token(self) -> None:
        for job_id in self.jobs:
            job_text = self._job_text(job_id)
            if job_id == "pre-commit":
                self.assertIn("GH_TOKEN", job_text)
            else:
                with self.subTest(job=job_id):
                    self.assertNotIn("GH_TOKEN", job_text)
                    self.assertNotIn("github.token", job_text)
                    self.assertNotIn("secrets.", job_text)

    def test_test_and_evidence_jobs_receive_no_token_or_secret(self) -> None:
        for job_id in ("test", "evidence"):
            job = self.jobs.get(job_id)
            if job is None:
                continue
            job_text = self._job_text(job_id)
            with self.subTest(job=job_id):
                self.assertNotIn("token", job_text.lower())
                self.assertNotIn("secret", job_text.lower())

    def test_ci_success_needs_split_gate(self) -> None:
        self.assertIn("split-gate", self.jobs["ci-success"]["needs"])


if __name__ == "__main__":
    unittest.main()
