"""Tests for the native coordinator caller workflow (issue #371).

Checks `.github/workflows/protobot-coordinator.yaml` against Appendix C
(Coordinator execution contract): the pinned upstream dispatch, the single
fixed matrix entry, the fixed non-cancelling concurrency group, the trigger
set, and the permission envelope. The status-issue validation step runs
against a fake `gh` CLI so the matrix construction is exercised, not only
read.
"""

from __future__ import annotations

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

if __package__:
    from scripts import host_tool
else:
    import host_tool

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
CALLER = WORKFLOWS / "protobot-coordinator.yaml"
SHIM = WORKFLOWS / "fullsend.yaml"
HARNESS = REPO_ROOT / ".fullsend" / "harness" / "protobot-coordinator.yaml"

PIN_RE = re.compile(
    r"^fullsend-ai/fullsend/\.github/workflows/reusable-dispatch\.yml@([0-9a-f]{40})$"
)
REPO_SLUG = "octo/example"
API_URL = "https://api.github.com"


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def triggers(workflow: dict) -> dict:
    # PyYAML (YAML 1.1) reads the bare key `on` as the boolean True.
    return workflow.get("on", workflow.get(True))


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def inner_expression(text: str) -> str:
    match = re.fullmatch(r"\$\{\{(.*)\}\}", squash(text), flags=re.DOTALL)
    assert match, f"not a single expression: {text!r}"
    return match.group(1).strip()


class CallerWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.caller = load(CALLER)
        cls.shim = load(SHIM)

    def test_pin_matches_installed_shim(self) -> None:
        caller_uses = self.caller["jobs"]["coordinator"]["uses"]
        shim_uses = self.shim["jobs"]["dispatch"]["uses"]
        caller_pin = PIN_RE.match(caller_uses)
        shim_pin = PIN_RE.match(shim_uses)
        self.assertIsNotNone(caller_pin, caller_uses)
        self.assertIsNotNone(shim_pin, shim_uses)
        self.assertEqual(caller_pin.group(1), shim_pin.group(1))

    def test_pin_line_is_upgrade_skill_format(self) -> None:
        line = next(
            ln
            for ln in CALLER.read_text(encoding="utf-8").splitlines()
            if "reusable-dispatch.yml@" in ln and "uses:" in ln
        )
        self.assertRegex(line, r"@[0-9a-f]{40}  # v\d+\.\d+\.\d+$")

    def test_trigger_set(self) -> None:
        on = triggers(self.caller)
        self.assertEqual(set(on), {"workflow_run", "issues", "workflow_dispatch"})
        for forbidden in ("pull_request", "pull_request_target"):
            self.assertNotIn(forbidden, on)

    def test_manual_dispatch_has_no_inputs(self) -> None:
        dispatch = triggers(self.caller)["workflow_dispatch"]
        self.assertFalse((dispatch or {}).get("inputs"))

    def test_workflow_run_has_no_branch_filter(self) -> None:
        # The filter matches the triggering run's head branch, which for a
        # `fullsend` run started by a PR close is the PR branch.
        self.assertNotIn("branches", triggers(self.caller)["workflow_run"])
        self.assertEqual(
            triggers(self.caller)["workflow_run"]["workflows"],
            ["CI Workflow", "fullsend"],
        )

    def test_workflow_run_names_match_real_workflows(self) -> None:
        self.assertEqual(load(WORKFLOWS / "ci-workflow.yaml")["name"], "CI Workflow")
        self.assertEqual(self.shim["name"], "fullsend")

    def test_concurrency_is_fixed_and_non_cancelling(self) -> None:
        concurrency = self.caller["concurrency"]
        self.assertIs(concurrency["cancel-in-progress"], False)
        self.assertIn("'protobot-coordinator'", concurrency["group"])
        # The reusable workflow's harness group must have another name.
        self.assertNotIn("fullsend-harness", concurrency["group"])

    def test_eligibility_expressions_match(self) -> None:
        group = squash(self.caller["concurrency"]["group"])
        condition = inner_expression(self.caller["jobs"]["prepare"]["if"])
        self.assertIn(condition, group)
        for expression in (group, condition):
            self.assertEqual(expression.count("("), expression.count(")"), expression)
        self.assertIn("vars.PROTOBOT_COORDINATOR_ENABLED == 'true'", condition)

    def test_fork_pull_request_close_path_is_accepted(self) -> None:
        # A fork close reaches the shim through `fullsend-fork-pr`, so the
        # shim run's own event is `workflow_run`. Both gates must accept it.
        group = squash(self.caller["concurrency"]["group"])
        condition = inner_expression(self.caller["jobs"]["prepare"]["if"])
        allowlist = """["issues","issue_comment","pull_request","workflow_run"]"""
        for expression in (group, condition):
            self.assertIn(allowlist, expression)

    def test_coordinator_runs_only_with_a_matrix(self) -> None:
        self.assertEqual(
            self.caller["jobs"]["coordinator"]["if"],
            "needs.prepare.outputs.matrix != ''",
        )

    def test_top_level_permissions_are_empty(self) -> None:
        self.assertEqual(self.caller["permissions"], {})

    def test_coordinator_permissions_match_shim_envelope(self) -> None:
        self.assertEqual(
            self.caller["jobs"]["coordinator"]["permissions"],
            self.shim["jobs"]["dispatch"]["permissions"],
        )

    def test_prepare_job_is_read_only(self) -> None:
        self.assertEqual(
            self.caller["jobs"]["prepare"]["permissions"],
            {"contents": "read", "issues": "read"},
        )

    def test_coordinator_passes_matrix_and_no_event_routing(self) -> None:
        with_inputs = self.caller["jobs"]["coordinator"]["with"]
        self.assertEqual(with_inputs["matrix"], "${{ needs.prepare.outputs.matrix }}")
        for ignored in ("event_action", "install_mode"):
            self.assertNotIn(ignored, with_inputs)

    def test_no_app_token_in_caller(self) -> None:
        text = CALLER.read_text(encoding="utf-8")
        for needle in (
            "mint-token",
            "create-github-app-token",
            "app-token",
            "PUSH_TOKEN",
        ):
            self.assertNotIn(needle, text)

    def test_run_blocks_do_not_interpolate_expressions(self) -> None:
        for name, job in self.caller["jobs"].items():
            for step in job.get("steps", []):
                self.assertNotIn(
                    "${{", step.get("run", ""), f"{name}: {step.get('name')}"
                )

    def test_harness_maps_status_issue_from_matrix_issue_number(self) -> None:
        harness = load(HARNESS)
        self.assertEqual(
            harness["env"]["runner"]["FULLSEND_COORDINATOR_STATUS_ISSUE"],
            "${ISSUE_NUMBER}",
        )


class PrepareStepTest(unittest.TestCase):
    """Runs the `prepare` step script against a fake `gh`."""

    @classmethod
    def setUpClass(cls) -> None:
        steps = {s["id"]: s for s in load(CALLER)["jobs"]["prepare"]["steps"]}
        cls.script = steps["matrix"]["run"]
        cls.auth_script = steps["authorize"]["run"]
        cls.auth_step = steps["authorize"]
        cls.matrix_step = steps["matrix"]
        # The gate rehearsal runs under a minimal PATH, so resolve host tools
        # explicitly and fail loudly rather than skip when one is missing.
        cls.bash = host_tool.require_host_binary("bash")
        cls.jq = host_tool.require_host_binary("jq")
        cls.cat = host_tool.require_host_binary("cat")

    def run_step(self, status_issue: str, issue: dict | None) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            payload = tmp_path / "issue.json"
            payload.write_text(json.dumps(issue or {}), encoding="utf-8")
            fake_gh = bin_dir / "gh"
            # Answer only the expected endpoint; anything else fails.
            fake_gh.write_text(
                "#!/bin/sh\n"
                f'[ "$1 $2" = "api repos/{REPO_SLUG}/issues/{status_issue}" ] || exit 9\n'
                f'cat "{payload}"\n',
                encoding="utf-8",
            )
            fake_gh.chmod(0o755)
            (bin_dir / "jq").symlink_to(self.jq)
            (bin_dir / "cat").symlink_to(self.cat)
            output = tmp_path / "github_output"
            output.touch()
            env = {
                "PATH": str(bin_dir),
                "GH_TOKEN": "unused",
                "STATUS_ISSUE": status_issue,
                "REPO": REPO_SLUG,
                "API_URL": API_URL,
                "GITHUB_OUTPUT": str(output),
            }
            result = subprocess.run(
                [self.bash, "-c", self.script],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            return result.returncode, output.read_text(encoding="utf-8")

    @staticmethod
    def issue(**overrides: object) -> dict:
        base = {
            "number": 705,
            "state": "open",
            "html_url": f"https://github.com/{REPO_SLUG}/issues/705",
            "repository_url": f"{API_URL}/repos/{REPO_SLUG}",
        }
        base.update(overrides)
        return base

    def test_valid_status_issue_builds_one_fixed_entry(self) -> None:
        code, output = self.run_step("705", self.issue())
        self.assertEqual(code, 0)
        line = next(ln for ln in output.splitlines() if ln.startswith("matrix="))
        matrix = json.loads(line.removeprefix("matrix="))
        self.assertEqual(list(matrix), ["include"])
        self.assertEqual(len(matrix["include"]), 1)
        entry = matrix["include"][0]
        self.assertEqual(
            entry,
            {
                "agent": "protobot-coordinator",
                "role": "retro",
                "source_repo": REPO_SLUG,
                "event_type": "workflow_dispatch",
                "event_payload": {
                    "issue": {
                        "number": 705,
                        "html_url": f"https://github.com/{REPO_SLUG}/issues/705",
                    }
                },
                "status_repo": REPO_SLUG,
                "status_number": "705",
            },
        )
        self.assertNotIn("token", line.lower())

    def test_rejects_missing_or_wrong_html_url(self) -> None:
        for url in (None, "", f"https://github.com/{REPO_SLUG}/issues/7"):
            with self.subTest(url=url):
                issue = self.issue(html_url=url)
                if url is None:
                    del issue["html_url"]
                code, output = self.run_step("705", issue)
                self.assertNotEqual(code, 0)
                self.assertEqual(output, "")

    def test_rejects_non_integer_status_issue(self) -> None:
        for bad in ("", "0", "07", "abc", "7 05", "-1"):
            with self.subTest(value=bad):
                code, output = self.run_step(bad, self.issue())
                self.assertNotEqual(code, 0)
                self.assertEqual(output, "")

    def test_rejects_pull_request(self) -> None:
        code, output = self.run_step("705", self.issue(pull_request={"url": "x"}))
        self.assertNotEqual(code, 0)
        self.assertEqual(output, "")

    def test_rejects_closed_issue(self) -> None:
        code, output = self.run_step("705", self.issue(state="closed"))
        self.assertNotEqual(code, 0)
        self.assertEqual(output, "")

    def test_rejects_issue_from_another_repository(self) -> None:
        other = self.issue(repository_url=f"{API_URL}/repos/other/repo")
        code, output = self.run_step("705", other)
        self.assertNotEqual(code, 0)
        self.assertEqual(output, "")


class AuthorizeStepTest(unittest.TestCase):
    """Runs the `authorize` step against a fake permission API."""

    @classmethod
    def setUpClass(cls) -> None:
        steps = {s["id"]: s for s in load(CALLER)["jobs"]["prepare"]["steps"]}
        cls.step = steps["authorize"]
        cls.matrix_step = steps["matrix"]
        cls.bash = host_tool.require_host_binary("bash")
        cls.jq = host_tool.require_host_binary("jq")

    def run_step(self, actor: str, role: str | None) -> tuple[int, str, str]:
        """`role` None makes the permission API call fail."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            fake_gh = bin_dir / "gh"
            body = json.dumps({"role_name": role, "user": {"permissions": {}}})
            if role is None:
                fake_gh.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
            else:
                fake_gh.write_text(
                    "#!/bin/sh\n"
                    f'[ "$1 $2" = "api repos/{REPO_SLUG}/collaborators/{actor}/permission" ] || exit 9\n'
                    f"printf '%s' '{body}' | {self.jq} -r \"$4\"\n",
                    encoding="utf-8",
                )
            fake_gh.chmod(0o755)
            output = tmp_path / "github_output"
            output.touch()
            env = {
                "PATH": str(bin_dir),
                "GH_TOKEN": "unused",
                "REPO": REPO_SLUG,
                "ACTOR": actor,
                "GITHUB_OUTPUT": str(output),
            }
            result = subprocess.run(
                [self.bash, "-c", self.step["run"]],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            return (
                result.returncode,
                output.read_text(encoding="utf-8").strip(),
                result.stdout + result.stderr,
            )

    def test_write_roles_are_authorized(self) -> None:
        for role in ("admin", "maintain", "write"):
            with self.subTest(role=role):
                code, output, _ = self.run_step("alice", role)
                self.assertEqual((code, output), (0, "authorized=true"))

    def test_lower_roles_are_not_authorized(self) -> None:
        for role in ("triage", "read", "none"):
            with self.subTest(role=role):
                code, output, _ = self.run_step("mallory", role)
                self.assertEqual((code, output), (0, "authorized=false"))

    def test_failed_permission_lookup_fails_closed(self) -> None:
        code, output, log = self.run_step("mallory", None)
        self.assertEqual((code, output), (0, "authorized=false"))
        self.assertIn("failing closed", log)

    def test_trusted_fullsend_bots_are_authorized_without_lookup(self) -> None:
        for bot in (
            "fullsend-ai-retro[bot]",
            "fullsend-ai-coder[bot]",
            "fullsend-ai[bot]",
        ):
            with self.subTest(bot=bot):
                code, output, _ = self.run_step(bot, None)
                self.assertEqual((code, output), (0, "authorized=true"))

    def test_other_bots_and_malformed_logins_are_not_authorized(self) -> None:
        for actor in ("dependabot[bot]", "fullsend-ai-evil[bot]", "", "a/b", "x y"):
            with self.subTest(actor=actor):
                code, output, _ = self.run_step(actor, "write")
                self.assertEqual((code, output), (0, "authorized=false"))

    def test_matrix_step_runs_only_when_authorized(self) -> None:
        self.assertEqual(
            self.matrix_step["if"], "steps.authorize.outputs.authorized == 'true'"
        )


if __name__ == "__main__":
    unittest.main()
