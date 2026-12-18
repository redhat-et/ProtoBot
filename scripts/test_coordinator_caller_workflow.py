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
    from scripts import fake_gh, host_tool
else:
    import fake_gh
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


class Null:
    """A missing context value: falsy, equal to null and the empty string."""

    def __getattr__(self, name: str) -> Null:
        return self

    def __eq__(self, other: object) -> bool:
        return other is None or other == "" or isinstance(other, Null)

    def __ne__(self, other: object) -> bool:
        return not self == other

    def __bool__(self) -> bool:
        return False

    def __hash__(self) -> int:
        return 0

    def __str__(self) -> str:
        return ""


class Ctx(dict):
    """Dotted access over nested dicts; a missing key reads as null."""

    def __getattr__(self, name: str) -> object:
        if name not in self:
            return Null()
        value = self[name]
        return Ctx(value) if isinstance(value, dict) else value


def _contains(haystack: object, needle: object) -> bool:
    if isinstance(haystack, str):
        return str(needle).lower() in haystack.lower()
    return needle in (haystack or [])


def _format(template: str, *args: object) -> str:
    for index, arg in enumerate(args):
        template = template.replace(f"{{{index}}}", str(arg))
    return template


def evaluate(expression: str, github: dict, variables: dict) -> object:
    """Evaluate the subset of GitHub expression syntax the caller uses."""
    source = squash(expression)
    source = source.replace("&&", " and ").replace("||", " or ")
    source = source.replace("fromJSON(", "json.loads(")
    source = source.replace("contains(", "_contains(").replace("format(", "_format(")
    scope = {
        "json": json,
        "_contains": _contains,
        "_format": _format,
        "github": Ctx(github),
        "vars": Ctx(variables),
    }
    return eval(
        source, {"__builtins__": {}}, scope
    )  # test-only; the input is the repo-owned workflow


REPOSITORY_ID = 4242
STATUS_ISSUE = "705"
ENABLED = {
    "PROTOBOT_COORDINATOR_ENABLED": "true",
    "FULLSEND_COORDINATOR_STATUS_ISSUE": STATUS_ISSUE,
}


def run_event(
    name: str, event: str, conclusion: str = "success", **extra: object
) -> dict:
    return {
        "event_name": "workflow_run",
        "run_id": 1,
        "repository_id": REPOSITORY_ID,
        "event": {
            "workflow_run": {
                "name": name,
                "event": event,
                "conclusion": conclusion,
                "head_repository": {"id": REPOSITORY_ID},
                **extra,
            }
        },
    }


def issue_event(action: str, number: int = 12, label: str | None = None) -> dict:
    event: dict = {"action": action, "issue": {"number": number}}
    if label:
        event["label"] = {"name": label}
    return {
        "event_name": "issues",
        "run_id": 1,
        "repository_id": REPOSITORY_ID,
        "event": event,
    }


def schedule_event(ref: str = "refs/heads/main") -> dict:
    return {
        "event_name": "schedule",
        "ref": ref,
        "run_id": 1,
        "repository_id": REPOSITORY_ID,
    }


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
        self.assertEqual(
            set(on), {"workflow_run", "issues", "workflow_dispatch", "schedule"}
        )
        for forbidden in ("pull_request", "pull_request_target"):
            self.assertNotIn(forbidden, on)

    def test_schedule_trigger_is_fixed_15_minute_cron(self) -> None:
        on = triggers(self.caller)
        self.assertEqual(on["schedule"], [{"cron": "*/15 * * * *"}])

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

    def test_documented_pin_matches_caller(self) -> None:
        pin = PIN_RE.match(self.caller["jobs"]["coordinator"]["uses"]).group(1)
        arch = REPO_ROOT / "Architecture.md"
        if not arch.exists():  # pre-move layout
            arch = REPO_ROOT / "docs" / "architecture.md"
        for doc in (
            arch,
            REPO_ROOT / "docs" / "architecture" / "ProtoBotV2.md",
        ):
            with self.subTest(doc=doc.name):
                text = doc.read_text(encoding="utf-8")
                self.assertIn(f"`{pin}`", text)
                self.assertIn(f"/blob/{pin}/", text)

    def test_trigger_types(self) -> None:
        on = triggers(self.caller)
        self.assertEqual(on["workflow_run"]["types"], ["completed"])
        self.assertEqual(
            on["issues"]["types"], ["closed", "reopened", "labeled", "unlabeled"]
        )

    def test_reusable_inputs_and_secrets(self) -> None:
        job = self.caller["jobs"]["coordinator"]
        self.assertEqual(
            set(job["with"]),
            {"mint_url", "gcp_region", "runner_image", "matrix"},
        )
        self.assertEqual(job["with"]["mint_url"], "${{ vars.FULLSEND_MINT_URL }}")
        self.assertEqual(job["with"]["gcp_region"], "${{ vars.FULLSEND_GCP_REGION }}")
        self.assertEqual(job["with"]["runner_image"], "ubuntu-24.04")
        self.assertEqual(
            set(job["secrets"]),
            set(self.shim["jobs"]["dispatch"]["secrets"])
            - {
                "FULLSEND_JIRA_TOKEN",
                "FULLSEND_JIRA_EMAIL",
                "FULLSEND_JIRA_CLIENT_ID",
                "FULLSEND_JIRA_CLIENT_SECRET",
            },
        )
        for name, value in job["secrets"].items():
            self.assertEqual(value, "${{ secrets." + name + " }}")

    def test_matrix_output_references_the_matrix_step(self) -> None:
        prepare = self.caller["jobs"]["prepare"]
        step_ids = [step.get("id") for step in prepare["steps"]]
        self.assertIn("matrix", step_ids)
        self.assertEqual(
            prepare["outputs"]["matrix"], "${{ steps.matrix.outputs.matrix }}"
        )
        self.assertEqual(
            self.caller["jobs"]["coordinator"]["with"]["matrix"],
            "${{ needs.prepare.outputs.matrix }}",
        )

    def gate(self, github: dict, variables: dict | None = None) -> bool:
        """Evaluate the group and the `if`, and require them to agree."""
        variables = ENABLED if variables is None else variables
        group = evaluate(
            inner_expression(self.caller["concurrency"]["group"]), github, variables
        )
        condition = evaluate(
            inner_expression(self.caller["jobs"]["prepare"]["if"]), github, variables
        )
        self.assertEqual(
            group == "protobot-coordinator", bool(condition), (github, group)
        )
        return bool(condition)

    def test_gate_workflow_run_cases(self) -> None:
        cases = [
            (
                "ci push main success",
                run_event("CI Workflow", "push", head_branch="main"),
                True,
            ),
            (
                "ci push main failure",
                run_event("CI Workflow", "push", "failure", head_branch="main"),
                True,
            ),
            (
                "ci push main skipped",
                run_event("CI Workflow", "push", "skipped", head_branch="main"),
                False,
            ),
            (
                "ci push other branch",
                run_event("CI Workflow", "push", head_branch="topic"),
                False,
            ),
            (
                "ci pull_request main",
                run_event("CI Workflow", "pull_request", head_branch="main"),
                False,
            ),
            ("shim issues", run_event("fullsend", "issues"), True),
            ("shim issue_comment", run_event("fullsend", "issue_comment"), True),
            ("shim pull_request", run_event("fullsend", "pull_request"), True),
            (
                "shim fork close (workflow_run)",
                run_event("fullsend", "workflow_run"),
                True,
            ),
            ("shim skipped", run_event("fullsend", "pull_request", "skipped"), False),
            ("shim failure", run_event("fullsend", "pull_request", "failure"), True),
            ("shim schedule", run_event("fullsend", "schedule"), False),
            ("other workflow", run_event("lint", "push", head_branch="main"), False),
        ]
        for label, github, expected in cases:
            with self.subTest(label):
                self.assertIs(self.gate(github), expected)
        fork = run_event("fullsend", "pull_request")
        fork["event"]["workflow_run"]["head_repository"]["id"] = 7
        self.assertIs(self.gate(fork), False)

    def test_gate_issue_cases(self) -> None:
        cases = [
            ("closed", issue_event("closed"), True),
            ("reopened", issue_event("reopened"), True),
            (
                "assignment-active",
                issue_event("labeled", label="assignment-active"),
                True,
            ),
            (
                "ready-to-code unlabeled",
                issue_event("unlabeled", label="ready-to-code"),
                True,
            ),
            ("needs-replan", issue_event("labeled", label="needs-replan"), True),
            ("other label", issue_event("labeled", label="bug"), False),
            ("opened", issue_event("opened"), False),
            ("edited", issue_event("edited"), False),
            (
                "status issue closed",
                issue_event("closed", number=int(STATUS_ISSUE)),
                False,
            ),
            (
                "status issue labeled",
                issue_event("labeled", int(STATUS_ISSUE), "assignment-active"),
                False,
            ),
        ]
        for label, github, expected in cases:
            with self.subTest(label):
                self.assertIs(self.gate(github), expected)

    def test_gate_dispatch_and_disabled_cases(self) -> None:
        dispatch = {
            "event_name": "workflow_dispatch",
            "ref": "refs/heads/main",
            "run_id": 1,
        }
        self.assertIs(self.gate(dispatch), True)
        self.assertIs(self.gate({**dispatch, "ref": "refs/heads/topic"}), False)
        disabled = {"PROTOBOT_COORDINATOR_ENABLED": "false"}
        self.assertIs(self.gate(dispatch, disabled), False)
        self.assertIs(self.gate(issue_event("closed"), disabled), False)
        self.assertIs(self.gate(run_event("fullsend", "issues"), {}), False)

    def test_gate_schedule_cases(self) -> None:
        self.assertIs(self.gate(schedule_event()), True)
        self.assertIs(self.gate(schedule_event("refs/heads/topic")), False)
        self.assertIs(self.gate(schedule_event("")), False)
        disabled = {"PROTOBOT_COORDINATOR_ENABLED": "false"}
        self.assertIs(self.gate(schedule_event(), disabled), False)
        self.assertIs(self.gate(schedule_event(), {}), False)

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

    def run_step(
        self,
        status_issue: str,
        issue: dict | None,
        event_name: str = "workflow_dispatch",
    ) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            fixtures = tmp_path / "fixtures"
            fixtures.mkdir()
            fake_gh.write(bin_dir)
            (bin_dir / "bash").symlink_to(self.bash)
            (bin_dir / "jq").symlink_to(self.jq)
            (bin_dir / "cat").symlink_to(self.cat)
            # The fixture is keyed by the requested issue number; a call
            # against any other endpoint hits fake_gh's unhandled-path exit.
            (fixtures / f"issue_{status_issue}.json").write_text(
                json.dumps(issue or {}), encoding="utf-8"
            )
            output = tmp_path / "github_output"
            output.touch()
            env = {
                "PATH": str(bin_dir),
                "GH_TOKEN": "unused",
                "STATUS_ISSUE": status_issue,
                "REPO": REPO_SLUG,
                "API_URL": API_URL,
                "EVENT_NAME": event_name,
                "GITHUB_OUTPUT": str(output),
                "FAKE_GH_DIR": str(fixtures),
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

    def test_schedule_run_carries_schedule_event_type(self) -> None:
        code, output = self.run_step("705", self.issue(), event_name="schedule")
        self.assertEqual(code, 0)
        line = next(ln for ln in output.splitlines() if ln.startswith("matrix="))
        matrix = json.loads(line.removeprefix("matrix="))
        self.assertEqual(matrix["include"][0]["event_type"], "schedule")

    def test_event_type_carries_the_real_event_name(self) -> None:
        for event_name in ("issues", "workflow_run", "workflow_dispatch"):
            with self.subTest(event_name=event_name):
                code, output = self.run_step("705", self.issue(), event_name=event_name)
                self.assertEqual(code, 0)
                line = next(
                    ln for ln in output.splitlines() if ln.startswith("matrix=")
                )
                matrix = json.loads(line.removeprefix("matrix="))
                self.assertEqual(matrix["include"][0]["event_type"], event_name)

    def test_malformed_event_name_is_rejected(self) -> None:
        code, output = self.run_step("705", self.issue(), event_name="bad/name")
        self.assertNotEqual(code, 0)
        self.assertEqual(output, "")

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
        cls.cat = host_tool.require_host_binary("cat")

    def run_step(
        self, actor: str, role: str | None, event_name: str = "workflow_dispatch"
    ) -> tuple[int, str, str]:
        """`role` None makes the permission API call fail."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            fixtures = tmp_path / "fixtures"
            fixtures.mkdir()
            fake_gh.write(bin_dir)
            (bin_dir / "bash").symlink_to(self.bash)
            (bin_dir / "jq").symlink_to(self.jq)
            (bin_dir / "cat").symlink_to(self.cat)
            env = {
                "PATH": str(bin_dir),
                "GH_TOKEN": "unused",
                "REPO": REPO_SLUG,
                "ACTOR": actor,
                "EVENT_NAME": event_name,
                "GITHUB_OUTPUT": str(tmp_path / "github_output"),
                "FAKE_GH_DIR": str(fixtures),
            }
            if role is None:
                # FAKE_GH_FAIL forces every invocation to fail before it is
                # parsed, matching the removed shim's unconditional exit 1.
                env["FAKE_GH_FAIL"] = "1"
            elif "/" not in actor:
                body = json.dumps({"role_name": role, "user": {"permissions": {}}})
                (fixtures / f"permission_{actor}.json").write_text(
                    body, encoding="utf-8"
                )
            else:
                # For malformed actors containing "/" (e.g. "a/b"), a per-actor
                # fixture file cannot be written at a path-shaped filename.
                # Instead, supply the generic fallback fixture (permission.json,
                # served by the collaborators/*/permission case in fake_gh.py)
                # with write permissions. If production correctly short-circuits,
                # this file is never read; if production regresses and calls the
                # lookup anyway, the API succeeds and sets authorized=true,
                # failing the test assertion instead of masking the regression
                # behind a missing-fixture error.
                body = json.dumps({"role_name": "write", "user": {"permissions": {}}})
                (fixtures / "permission.json").write_text(body, encoding="utf-8")
            output = Path(env["GITHUB_OUTPUT"])
            output.touch()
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

    def test_trusted_bots_are_authorized_without_lookup(self) -> None:
        for bot in (
            "fullsend-ai-retro[bot]",
            "fullsend-ai-coder[bot]",
            "fullsend-ai[bot]",
            "github-merge-queue[bot]",
        ):
            with self.subTest(bot=bot):
                code, output, _ = self.run_step(bot, None)
                self.assertEqual((code, output), (0, "authorized=true"))

    def test_other_bots_and_malformed_logins_are_not_authorized(self) -> None:
        for actor in ("dependabot[bot]", "fullsend-ai-evil[bot]", "", "a/b", "x y"):
            with self.subTest(actor=actor):
                code, output, _ = self.run_step(actor, "write")
                self.assertEqual((code, output), (0, "authorized=false"))

    def test_schedule_event_admits_github_actions_bot(self) -> None:
        # role=None forces every gh call to fail, proving no permission
        # lookup happens for the schedule admission path.
        code, output, _ = self.run_step(
            "github-actions[bot]", None, event_name="schedule"
        )
        self.assertEqual((code, output), (0, "authorized=true"))

    def test_schedule_event_user_actor_uses_standard_policy(self) -> None:
        # The user who changed the default branch or last edited the cron
        # becomes the schedule run's actor (GitHub docs); that actor goes
        # through the standard collaborator-permission policy.
        for role in ("admin", "maintain", "write"):
            with self.subTest(role=role):
                code, output, _ = self.run_step("alice", role, event_name="schedule")
                self.assertEqual((code, output), (0, "authorized=true"))

    def test_schedule_event_fails_closed_for_unauthorized_actors(self) -> None:
        for role in ("triage", "read", "none", None):
            with self.subTest(role=role):
                code, output, _ = self.run_step("mallory", role, event_name="schedule")
                self.assertEqual((code, output), (0, "authorized=false"))

    def test_github_actions_bot_is_not_admitted_for_other_events(self) -> None:
        for event_name in ("workflow_dispatch", "workflow_run", "issues"):
            with self.subTest(event_name=event_name):
                code, output, _ = self.run_step(
                    "github-actions[bot]", None, event_name=event_name
                )
                self.assertEqual((code, output), (0, "authorized=false"))

    def test_schedule_event_unauthorized_actor_logs_error(self) -> None:
        code, output, log = self.run_step("mallory", "read", event_name="schedule")
        self.assertEqual((code, output), (0, "authorized=false"))
        self.assertIn("::error::Scheduled run actor mallory is not authorized", log)

    def test_malformed_actor_cannot_inject_workflow_commands(self) -> None:
        for actor in ("evil::error::x", "a b", "x\n::error::pwned", "evil]::"):
            with self.subTest(actor=actor):
                code, output, log = self.run_step(actor, None, event_name="schedule")
                self.assertEqual((code, output), (0, "authorized=false"))
                self.assertNotIn("::error::x", log)
                self.assertNotIn("::error::pwned", log)

    def test_schedule_event_edge_actors(self) -> None:
        for actor in ("", "a/b", "GitHub-Actions[Bot]", "x y"):
            with self.subTest(actor=actor):
                code, output, _ = self.run_step(actor, None, event_name="schedule")
                self.assertEqual((code, output), (0, "authorized=false"))

    def test_schedule_event_admits_trusted_bots_via_standard_policy(self) -> None:
        for bot in ("fullsend-ai[bot]", "fullsend-ai-coder[bot]"):
            with self.subTest(bot=bot):
                code, output, _ = self.run_step(bot, None, event_name="schedule")
                self.assertEqual((code, output), (0, "authorized=true"))

    def test_matrix_step_runs_only_when_authorized(self) -> None:
        self.assertEqual(
            self.matrix_step["if"], "steps.authorize.outputs.authorized == 'true'"
        )


if __name__ == "__main__":
    unittest.main()
