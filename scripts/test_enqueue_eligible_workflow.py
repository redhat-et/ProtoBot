"""Tests for the unattended enqueue workflow (issue #1181).

Checks `.github/workflows/enqueue-eligible.yaml` against the "Unattended
merge for eligible Fullsend implementation pull requests" section of
docs/architecture/ProtoBotV2.md: the trigger set, the empty workflow-level
permission envelope, the read-only job permissions, the pinned actions,
the rollout gate (inert until FULLSEND_UNATTENDED_ENQUEUE_ENABLED is
"true"), the non-cancelling per-pull-request concurrency group, the
fail-closed eligibility step, and the env-only passing of GitHub
expressions (no `${{ }}` inside `run:` blocks).
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml

if __package__:
    from scripts import test_coordinator_caller_workflow as coord
else:
    import test_coordinator_caller_workflow as coord

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "enqueue-eligible.yaml"

CHECKOUT_PIN = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
SETUP_GO_PIN = "actions/setup-go@d8cbb8045d7f43706b9177cceb36c1f91a6644d5"
APP_TOKEN_PIN = (
    "actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc"
)

ENABLED = {"FULLSEND_UNATTENDED_ENQUEUE_ENABLED": "true"}

SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def triggers(workflow: dict) -> dict:
    # PyYAML (YAML 1.1) reads the bare key `on` as the boolean True.
    return workflow.get("on", workflow.get(True))


def walk(node: object):
    """Yield every (key, value) pair in a nested mapping."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield key, value
            yield from walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk(item)


def pull_request_event(label: str = "ready-for-merge") -> dict:
    return {
        "event_name": "pull_request",
        "run_id": 1,
        "repository_id": 4242,
        "event": {
            "action": "labeled",
            "label": {"name": label},
            "pull_request": {"number": 42},
            "repository": {"default_branch": "main"},
        },
    }


def review_event(state: str = "approved") -> dict:
    return {
        "event_name": "pull_request_review",
        "run_id": 1,
        "repository_id": 4242,
        "event": {
            "action": "submitted",
            "review": {"state": state},
            "pull_request": {"number": 42},
            "repository": {"default_branch": "main"},
        },
    }


def workflow_run_event(
    conclusion: str = "success",
    event: str = "pull_request",
    head_repo_id: int = 4242,
) -> dict:
    return {
        "event_name": "workflow_run",
        "run_id": 1,
        "repository_id": 4242,
        "event": {
            "workflow_run": {
                "name": "CI Workflow",
                "conclusion": conclusion,
                "event": event,
                "head_repository": {"id": head_repo_id},
                "pull_requests": [{"number": 42}],
            },
            "repository": {"default_branch": "main"},
        },
    }


class EnqueueEligibleWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.workflow = load(WORKFLOW)
        cls.job = cls.workflow["jobs"]["enqueue"]
        cls.steps = cls.job["steps"]

    def step(self, step_id: str) -> dict:
        return next(s for s in self.steps if s.get("id") == step_id)

    def gate(self, github: dict, variables: dict | None = None) -> bool:
        variables = ENABLED if variables is None else variables
        condition = coord.inner_expression(self.job["if"])
        return bool(coord.evaluate(condition, github, variables))

    def test_name(self) -> None:
        self.assertEqual(
            self.workflow["name"],
            "Enqueue eligible Fullsend implementation pull requests",
        )

    def test_trigger_set_is_exactly_the_three_events(self) -> None:
        on = triggers(self.workflow)
        self.assertEqual(
            set(on), {"pull_request_review", "pull_request", "workflow_run"}
        )
        self.assertEqual(on["pull_request_review"]["types"], ["submitted"])
        self.assertEqual(on["pull_request"]["types"], ["labeled"])
        self.assertEqual(on["workflow_run"]["types"], ["completed"])
        self.assertEqual(on["workflow_run"]["workflows"], ["CI Workflow"])
        for forbidden in (
            "pull_request_target",
            "schedule",
            "workflow_dispatch",
            "push",
            "merge_group",
        ):
            self.assertNotIn(forbidden, on)

    def test_workflow_level_permissions_are_empty(self) -> None:
        self.assertEqual(self.workflow["permissions"], {})

    def test_job_permissions_are_read_only(self) -> None:
        self.assertEqual(
            self.job["permissions"],
            {
                "contents": "read",
                "pull-requests": "read",
                "issues": "read",
                "checks": "read",
            },
        )

    def test_no_write_permissions_and_no_id_token_anywhere(self) -> None:
        for key, value in walk(self.workflow):
            self.assertNotEqual(key, "id-token")
            if key == "permissions":
                for scope, access in value.items():
                    self.assertEqual(access, "read", f"{scope}: {access}")
        self.assertNotIn("contents: write", self.text)
        self.assertNotIn("pull-requests: write", self.text)
        self.assertNotIn("permission-contents", self.text)
        self.assertNotIn("permission-pull-requests", self.text)

    def test_single_job(self) -> None:
        self.assertEqual(list(self.workflow["jobs"]), ["enqueue"])
        self.assertEqual(self.job["name"], "Evaluate and enqueue")
        self.assertEqual(self.job["runs-on"], "ubuntu-24.04")

    def test_checkout_is_pinned_and_reads_only_the_default_branch(self) -> None:
        checkout = next(
            s for s in self.steps if s["uses"].startswith("actions/checkout@")
        )
        self.assertEqual(checkout["uses"], CHECKOUT_PIN)
        pin = checkout["uses"].split("@", 1)[1]
        self.assertRegex(pin, SHA_RE)
        self.assertEqual(
            checkout["with"]["ref"], "${{ github.event.repository.default_branch }}"
        )
        self.assertIs(checkout["with"]["persist-credentials"], False)

    def test_setup_go_is_pinned_and_uses_the_validator_module(self) -> None:
        setup_go = next(
            s for s in self.steps if s["uses"].startswith("actions/setup-go@")
        )
        self.assertEqual(setup_go["uses"], SETUP_GO_PIN)
        self.assertEqual(setup_go["with"]["go-version-file"], "validator/go.mod")

    def test_app_token_step_mints_only_merge_queues_write(self) -> None:
        mint = self.step("app-token")
        self.assertEqual(mint["uses"], APP_TOKEN_PIN)
        pin = mint["uses"].split("@", 1)[1]
        self.assertRegex(pin, SHA_RE)
        self.assertEqual(
            mint["with"]["client-id"],
            "${{ secrets.FULLSEND_ENQUEUE_APP_CLIENT_ID }}",
        )
        self.assertEqual(
            mint["with"]["private-key"],
            "${{ secrets.FULLSEND_ENQUEUE_APP_PRIVATE_KEY }}",
        )
        self.assertEqual(mint["with"]["permission-merge-queues"], "write")
        permission_keys = [k for k in mint["with"] if k.startswith("permission-")]
        self.assertEqual(permission_keys, ["permission-merge-queues"])

    def test_mint_and_enqueue_run_only_when_eligible(self) -> None:
        for step_id in ("app-token", "enqueue"):
            self.assertEqual(
                self.step(step_id)["if"],
                "steps.evaluate.outputs.eligible == 'true'",
                step_id,
            )

    def test_evaluate_step_is_fail_closed(self) -> None:
        evaluate = self.step("evaluate")
        self.assertEqual(evaluate["if"], "steps.pr.outputs.number != ''")
        run = evaluate["run"]
        self.assertIn("enqueue_eligible_pr.py", run)
        self.assertIn("eligible=false", run)
        self.assertIn("jq -e", run)

    def test_rollout_gate_references_the_variable_and_is_inert_when_unset(self) -> None:
        condition = coord.inner_expression(self.job["if"])
        self.assertIn("vars.FULLSEND_UNATTENDED_ENQUEUE_ENABLED == 'true'", condition)
        payloads = [
            pull_request_event(),
            review_event(),
            workflow_run_event(),
        ]
        for payload in payloads:
            with self.subTest(event=payload["event_name"]):
                self.assertIs(self.gate(payload, {}), False)
                self.assertIs(self.gate(payload, ENABLED), True)

    def test_rollout_gate_rejects_wrong_event_details(self) -> None:
        cases = [
            ("label is not ready-for-merge", pull_request_event("bug"), False),
            ("review is not approved", review_event("changes_requested"), False),
            ("ci run failed", workflow_run_event(conclusion="failure"), False),
            ("ci run was for a push", workflow_run_event(event="push"), False),
            ("ci run for a fork head", workflow_run_event(head_repo_id=7), False),
        ]
        for label, payload, expected in cases:
            with self.subTest(label):
                self.assertIs(self.gate(payload), expected)

    def test_concurrency_is_per_pull_request_and_non_cancelling(self) -> None:
        concurrency = self.workflow["concurrency"]
        self.assertIs(concurrency["cancel-in-progress"], False)
        group = coord.squash(concurrency["group"])
        self.assertIn("enqueue-eligible-", group)
        self.assertIn("github.event.pull_request.number", group)
        self.assertIn("github.event.workflow_run.pull_requests[0].number", group)

    def test_run_blocks_do_not_interpolate_expressions(self) -> None:
        for step in self.steps:
            run = step.get("run", "")
            self.assertNotIn("${{", run, f"step: {step.get('name')}")
            self.assertNotIn("github.event", run, f"step: {step.get('name')}")

    def test_no_reference_to_ci_workflow_yaml(self) -> None:
        self.assertNotIn("ci-workflow", self.text)

    def test_no_contents_write_or_merge_write_scopes_outside_the_app_token(
        self,
    ) -> None:
        # The only write grant in the file is the enqueue App token's
        # merge_queues: write; the job itself stays read-only.
        self.assertEqual(self.text.count("permission-merge-queues"), 1)
        self.assertNotIn("contents: write", self.text)
        self.assertNotIn("merge_group", self.text)

    def test_enqueue_step_passes_both_tokens_via_env(self) -> None:
        enqueue = self.step("enqueue")
        self.assertEqual(enqueue["env"]["GH_TOKEN_READ"], "${{ github.token }}")
        self.assertEqual(
            enqueue["env"]["GH_TOKEN_ENQUEUE"],
            "${{ steps.app-token.outputs.token }}",
        )
        self.assertIn("--enqueue", enqueue["run"])


if __name__ == "__main__":
    unittest.main()
