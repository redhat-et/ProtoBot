"""Tests for the conflict-dispatch caller workflow (issue #880).

Checks `.github/workflows/conflict-dispatch.yaml` against the issue #880
contract: the `workflow_dispatch`-only trigger with one required string
input, the empty top-level permission map, the per-pull-request concurrency
group, the pinned upstream dispatch, the single matrix entry, and the
permission envelope of the dispatch job. The `prepare` steps run against
the shared hermetic fake `gh` CLI from `scripts/fake_gh.py` so the skip
conditions and the matrix construction are exercised, not only read.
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
    from scripts import conflict_router, fake_gh, host_tool
else:
    import conflict_router
    import fake_gh
    import host_tool

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
DISPATCH = WORKFLOWS / "conflict-dispatch.yaml"
COORDINATOR = WORKFLOWS / "protobot-coordinator.yaml"
FULLSEND_CONFIG = REPO_ROOT / ".fullsend" / "config.yaml"

PIN_RE = re.compile(
    r"^fullsend-ai/fullsend/\.github/workflows/reusable-dispatch\.yml@([0-9a-f]{40})$"
)
REPO_SLUG = "octo/example"
PR_NUMBER = "42"
HEAD_SHA = "a" * 40
HEAD_REF = "agent/42-fix"
BASE_REF = "main"


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def triggers(workflow: dict) -> dict:
    # PyYAML (YAML 1.1) reads the bare key `on` as the boolean True.
    return workflow.get("on", workflow.get(True))


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class DispatchWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dispatch = load(DISPATCH)
        cls.coordinator = load(COORDINATOR)

    def test_trigger_set_is_workflow_dispatch_only(self) -> None:
        on = triggers(self.dispatch)
        self.assertEqual(set(on), {"workflow_dispatch"})
        for forbidden in (
            "pull_request",
            "pull_request_target",
            "push",
            "issues",
            "workflow_run",
        ):
            self.assertNotIn(forbidden, on)

    def test_dispatch_input_is_one_required_string(self) -> None:
        inputs = triggers(self.dispatch)["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"pr_number"})
        self.assertEqual(inputs["pr_number"]["required"], True)
        self.assertEqual(inputs["pr_number"]["type"], "string")

    def test_top_level_permissions_are_empty(self) -> None:
        self.assertEqual(self.dispatch["permissions"], {})

    def test_concurrency_group_is_per_pull_request(self) -> None:
        concurrency = self.dispatch["concurrency"]
        self.assertIn("inputs.pr_number", concurrency["group"])
        self.assertIs(concurrency["cancel-in-progress"], False)

    def test_both_jobs_are_gated_on_main(self) -> None:
        for name, job in self.dispatch["jobs"].items():
            with self.subTest(job=name):
                self.assertIn("github.ref == 'refs/heads/main'", squash(job["if"]))

    def test_reusable_dispatch_pin_matches_coordinator(self) -> None:
        uses = self.dispatch["jobs"]["dispatch"]["uses"]
        coordinator_uses = self.coordinator["jobs"]["coordinator"]["uses"]
        pin = PIN_RE.match(uses)
        coordinator_pin = PIN_RE.match(coordinator_uses)
        self.assertIsNotNone(pin, uses)
        self.assertIsNotNone(coordinator_pin, coordinator_uses)
        # The pin must match the coordinator's; the coordinator workflow
        # is the source of truth for the pinned reusable dispatch.
        self.assertEqual(pin.group(1), coordinator_pin.group(1))

    def test_pin_line_is_upgrade_skill_format(self) -> None:
        line = next(
            ln
            for ln in DISPATCH.read_text(encoding="utf-8").splitlines()
            if "reusable-dispatch.yml@" in ln and "uses:" in ln
        )
        self.assertRegex(line, r"@[0-9a-f]{40}  # v\d+\.\d+\.\d+$")

    def test_dispatch_permissions_match_coordinator_envelope(self) -> None:
        self.assertEqual(
            self.dispatch["jobs"]["dispatch"]["permissions"],
            {
                "actions": "write",
                "id-token": "write",
                "contents": "write",
                "issues": "write",
                "packages": "read",
                "pull-requests": "write",
            },
        )

    def test_prepare_permissions_are_read_only(self) -> None:
        self.assertEqual(
            self.dispatch["jobs"]["prepare"]["permissions"],
            {
                "actions": "read",
                "contents": "read",
                "issues": "read",
                "pull-requests": "read",
            },
        )

    def test_router_and_prepare_jobs_have_actions_read(self) -> None:
        router = load(WORKFLOWS / "conflict-router.yaml")
        for name, permissions in (
            ("router", router["jobs"]["conflict-router"]["permissions"]),
            ("prepare", self.dispatch["jobs"]["prepare"]["permissions"]),
        ):
            with self.subTest(job=name):
                self.assertEqual(permissions.get("actions"), "read")

    def test_dispatch_runs_only_with_a_matrix(self) -> None:
        self.assertIn(
            "needs.prepare.outputs.matrix != ''",
            self.dispatch["jobs"]["dispatch"]["if"],
        )

    def test_reusable_inputs_and_secrets(self) -> None:
        job = self.dispatch["jobs"]["dispatch"]
        self.assertEqual(
            set(job["with"]),
            {"mint_url", "gcp_region", "runner_image", "matrix"},
        )
        self.assertEqual(job["with"]["mint_url"], "${{ vars.FULLSEND_MINT_URL }}")
        self.assertEqual(job["with"]["gcp_region"], "${{ vars.FULLSEND_GCP_REGION }}")
        self.assertEqual(job["with"]["runner_image"], "ubuntu-24.04")
        self.assertEqual(job["with"]["matrix"], "${{ needs.prepare.outputs.matrix }}")
        self.assertEqual(
            set(job["secrets"]),
            set(self.coordinator["jobs"]["coordinator"]["secrets"]),
        )
        for name, value in job["secrets"].items():
            self.assertEqual(value, "${{ secrets." + name + " }}")

    def test_prepare_has_no_checkout_and_no_collaborators_api(self) -> None:
        text = DISPATCH.read_text(encoding="utf-8")
        self.assertNotIn("actions/checkout", text)
        for step in self.dispatch["jobs"]["prepare"]["steps"]:
            self.assertNotIn("collaborators", step.get("run", ""))

    def test_workflow_reads_only_main_ref(self) -> None:
        text = DISPATCH.read_text(encoding="utf-8")
        for match in re.findall(r"refs/heads/[A-Za-z0-9._-]+", text):
            self.assertEqual(match, "refs/heads/main")

    def test_run_blocks_do_not_interpolate_expressions(self) -> None:
        for name, job in self.dispatch["jobs"].items():
            for step in job.get("steps", []):
                self.assertNotIn(
                    "${{", step.get("run", ""), f"{name}: {step.get('name')}"
                )

    def test_handoff_count_counts_bot_comments_only(self) -> None:
        text = DISPATCH.read_text(encoding="utf-8")
        self.assertIn('select(.user.type == "Bot")', text)

    def _inflight_probe_line(self) -> str:
        text = DISPATCH.read_text(encoding="utf-8")
        probe = next(
            (
                ln
                for ln in text.splitlines()
                if ln.lstrip().startswith("inflight_count=") and "jq" in ln
            ),
            None,
        )
        if probe is None:
            self.fail("no inflight_count= jq probe line in the workflow")
        return probe

    def test_status_comment_gate_probes_agent_status_marker(self) -> None:
        probe = self._inflight_probe_line()
        self.assertIn('contains("<!-- fullsend:status:terminal -->")', probe)
        self.assertIn('select(.user.type == "Bot")', probe)
        self.assertIn('contains("<!-- fullsend:agent-status:")', probe)

    def test_status_markers_match_router_constants(self) -> None:
        # The workflow gate and the router encode the same fullsend
        # status-comment contract; the literals must not drift apart.
        # Assert on the jq probe line, not the whole file, so a marker
        # left in a comment cannot satisfy the check.
        probe = self._inflight_probe_line()
        self.assertIn(conflict_router.AGENT_STATUS_MARKER_PREFIX, probe)
        self.assertIn(conflict_router.STATUS_TERMINAL_MARKER, probe)

    def test_comments_are_fetched_once(self) -> None:
        # Scope to the prepare job's run scripts and count every `gh api`
        # call that targets the issue comments endpoint, with or without
        # --paginate, so a duplicate fetch cannot hide behind a flag.
        scripts = [
            step.get("run", "") for step in self.dispatch["jobs"]["prepare"]["steps"]
        ]
        fetches = re.findall(r"gh api\b[^\n]*?/comments", "\n".join(scripts))
        self.assertEqual(len(fetches), 1, fetches)

    def test_head_repo_comparison_is_case_insensitive(self) -> None:
        text = DISPATCH.read_text(encoding="utf-8")
        self.assertTrue(
            "ascii_downcase" in text or "tr 'A-Z' 'a-z'" in text,
            "head repository comparison must lowercase both sides",
        )

    def test_fix_handoff_cap_uses_router_regex(self) -> None:
        text = DISPATCH.read_text(encoding="utf-8")
        self.assertIn("^[1-9][0-9]*$", text)
        self.assertIn("-le 1000", text)

    def test_run_name_is_set_from_pr_number(self) -> None:
        text = DISPATCH.read_text(encoding="utf-8")
        # Quoted: an unquoted `#` would start a YAML comment and the run
        # name would collapse to "conflict-dispatch".
        self.assertIn('run-name: "conflict-dispatch #${{ inputs.pr_number }}"', text)
        self.assertEqual(
            self.dispatch["run-name"],
            "conflict-dispatch #${{ inputs.pr_number }}",
        )

    def test_conflict_dispatch_probe_does_not_filter_by_branch(self) -> None:
        text = DISPATCH.read_text(encoding="utf-8")
        probe = next(
            ln for ln in text.splitlines() if "--workflow conflict-dispatch.yaml" in ln
        )
        self.assertIn("--status", probe)
        self.assertNotIn("--branch", probe)
        self.assertIn('--status "${status}"', text)
        self.assertIn("for status in queued in_progress", text)
        self.assertIn("databaseId,displayTitle,status", text)
        # The self-exclusion keeps the current run from counting.
        self.assertIn("databaseId != ($self | tonumber)", text)

    def test_fullsend_probe_keeps_branch_filter(self) -> None:
        text = DISPATCH.read_text(encoding="utf-8")
        probe = next(ln for ln in text.splitlines() if "--workflow fullsend.yaml" in ln)
        self.assertIn("--branch", probe)


CONFLICT_FIX_HARNESS = REPO_ROOT / ".fullsend" / "harness" / "conflict-fix.yaml"
FIX_HARNESS = REPO_ROOT / ".fullsend" / "harness" / "fix.yaml"


class ConflictFixHarnessTests(unittest.TestCase):
    """Checks the conflict-fix harness against the pinned contract (issue #880)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.text = CONFLICT_FIX_HARNESS.read_text(encoding="utf-8")
        cls.data = yaml.safe_load(cls.text)
        cls.fix_text = FIX_HARNESS.read_text(encoding="utf-8")

    def test_base_line_matches_fix_harness(self) -> None:
        base = next(ln for ln in self.text.splitlines() if ln.startswith("base:"))
        fix_base = next(
            ln for ln in self.fix_text.splitlines() if ln.startswith("base:")
        )
        self.assertEqual(base, fix_base)

    def test_trigger_is_false(self) -> None:
        self.assertIn('trigger: "false"', self.text)
        self.assertEqual(self.data["trigger"], "false")

    def test_pr_number_mapped_in_both_contexts(self) -> None:
        for context in ("runner", "sandbox"):
            with self.subTest(context=context):
                self.assertEqual(
                    self.data["env"][context]["PR_NUMBER"], "${ISSUE_NUMBER}"
                )

    def test_iteration_cap_human_is_20_in_both_contexts(self) -> None:
        for context in ("runner", "sandbox"):
            with self.subTest(context=context):
                self.assertEqual(self.data["env"][context]["ITERATION_CAP_HUMAN"], "20")

    def test_fix_conflict_update_strategy_is_rebase_in_both_contexts(self) -> None:
        for context in ("runner", "sandbox"):
            with self.subTest(context=context):
                self.assertEqual(
                    self.data["env"][context]["FIX_CONFLICT_UPDATE_STRATEGY"],
                    "rebase",
                )

    def test_human_instruction_mentions_rebase(self) -> None:
        for context in ("runner", "sandbox"):
            with self.subTest(context=context):
                self.assertIn("rebase", self.data["env"][context]["HUMAN_INSTRUCTION"])

    def test_trigger_source_is_conflict_dispatch_in_both_contexts(self) -> None:
        for context in ("runner", "sandbox"):
            with self.subTest(context=context):
                self.assertEqual(
                    self.data["env"][context]["TRIGGER_SOURCE"],
                    "conflict-dispatch",
                )

    def test_pre_agent_head_is_all_zeros(self) -> None:
        self.assertEqual(self.data["env"]["runner"]["PRE_AGENT_HEAD"], "0" * 40)


def _pr_view(**overrides: object) -> dict:
    view = {
        "state": "OPEN",
        "headRefName": HEAD_REF,
        "headRefOid": HEAD_SHA,
        "headRepository": {"name": "example"},
        "headRepositoryOwner": {"login": "octo"},
        "baseRefName": BASE_REF,
        "mergeable": "CONFLICTING",
        "labels": [{"name": "merge-conflict"}, {"name": "needs-human"}],
        "url": f"https://github.com/{REPO_SLUG}/pull/{PR_NUMBER}",
        "isCrossRepository": False,
    }
    view.update(overrides)
    return view


class PrepareStepTest(unittest.TestCase):
    """Runs the `prepare` steps against a fake `gh`."""

    @classmethod
    def setUpClass(cls) -> None:
        steps = {s.get("id"): s for s in load(DISPATCH)["jobs"]["prepare"]["steps"]}
        cls.validate_script = steps["validate"]["run"]
        cls.matrix_script = steps["matrix"]["run"]
        cls.bash = host_tool.require_host_binary("bash")
        cls.jq = host_tool.require_host_binary("jq")
        cls.python3 = host_tool.require_host_binary("python3")

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)
        self.fixtures = tmp / "fixtures"
        self.fixtures.mkdir()
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        fake_gh.write(bin_dir)
        (bin_dir / "bash").symlink_to(self.bash)
        (bin_dir / "python3").symlink_to(self.python3)
        (bin_dir / "jq").symlink_to(self.jq)
        (bin_dir / "wc").symlink_to(host_tool.require_host_binary("wc"))
        (bin_dir / "cat").symlink_to(host_tool.require_host_binary("cat"))
        (bin_dir / "tr").symlink_to(host_tool.require_host_binary("tr"))
        (bin_dir / "sleep").symlink_to(host_tool.require_host_binary("sleep"))
        self.path = str(bin_dir)
        self.output = tmp / "github_output"
        self.output.touch()

    def _write_json(self, name: str, obj: object) -> None:
        (self.fixtures / name).write_text(json.dumps(obj), encoding="utf-8")

    def _env(self, **extra: str) -> dict:
        env = {
            "PATH": self.path,
            "GH_TOKEN": "unused",  # pragma: allowlist secret
            "REPO": REPO_SLUG,
            "PR_NUMBER": PR_NUMBER,
            "FAKE_GH_DIR": str(self.fixtures),
            "FAKE_GH_LOG": str(Path(self._tmp.name) / "gh.log"),
            "GITHUB_OUTPUT": str(self.output),
            # Production always sets GITHUB_RUN_ID; the self-exclusion
            # test pins it to 987654321.
            "GITHUB_RUN_ID": "987654321",
        }
        env.update(extra)
        return env

    def _happy(self) -> None:
        self._write_json("view.json", _pr_view())
        self._write_json("comments.json", [])

    def _run_step(self, script: str, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.bash, "-c", script],
            env=self._env(**extra),
            capture_output=True,
            text=True,
            check=False,
        )

    def _matrix_output(self) -> str:
        return self.output.read_text(encoding="utf-8")

    def test_validate_accepts_plain_positive_integers(self) -> None:
        for good in ("1", "42", "880"):
            with self.subTest(value=good):
                result = self._run_step(self.validate_script, PR_NUMBER=good)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_validate_rejects_malformed_numbers(self) -> None:
        for bad in ("", "0", "07", "abc", "-1", "4 2"):
            with self.subTest(value=bad):
                result = self._run_step(self.validate_script, PR_NUMBER=bad)
                self.assertNotEqual(result.returncode, 0)

    def test_happy_path_builds_one_fixed_entry(self) -> None:
        self._happy()

        result = self._run_step(self.matrix_script)

        self.assertEqual(result.returncode, 0, result.stderr)
        line = next(
            ln for ln in self._matrix_output().splitlines() if ln.startswith("matrix=")
        )
        matrix = json.loads(line.removeprefix("matrix="))
        self.assertEqual(list(matrix), ["include"])
        expected_entry = {
            "agent": "conflict-fix",
            "role": "coder",
            "source_repo": REPO_SLUG,
            "event_type": "workflow_dispatch",
            "event_payload": {
                "pull_request": {
                    "number": int(PR_NUMBER),
                    "html_url": f"https://github.com/{REPO_SLUG}/pull/{PR_NUMBER}",
                    "head": {"ref": HEAD_REF, "sha": HEAD_SHA},
                    "base": {"ref": BASE_REF},
                }
            },
            "status_repo": REPO_SLUG,
            "status_number": PR_NUMBER,
        }
        self.assertEqual(matrix["include"], [expected_entry])

    def test_dispatch_probe_logs_run_name_query_without_branch(self) -> None:
        self._happy()

        result = self._run_step(self.matrix_script)

        self.assertEqual(result.returncode, 0, result.stderr)
        log = (Path(self._tmp.name) / "gh.log").read_text(encoding="utf-8")
        dispatch_lines = [
            ln for ln in log.splitlines() if "conflict-dispatch.yaml" in ln
        ]
        self.assertEqual(len(dispatch_lines), 2)
        statuses = []
        for line in dispatch_lines:
            self.assertIn("--status", line)
            self.assertIn("--limit 20", line)
            self.assertIn("databaseId,displayTitle,status", line)
            self.assertNotIn("--branch", line)
            marker = "--status "
            statuses.append(line.split(marker, 1)[1].split()[0])
        self.assertEqual(statuses, ["queued", "in_progress"])

    def _assert_skipped(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("::notice::", result.stdout)
        self.assertIn("matrix=\n", self._matrix_output() + "\n")

    def _assert_dispatched(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("::notice::", result.stdout)
        line = next(
            ln for ln in self._matrix_output().splitlines() if ln.startswith("matrix=")
        )
        matrix = json.loads(line.removeprefix("matrix="))
        self.assertEqual(matrix["include"][0]["agent"], "conflict-fix")
        self.assertEqual(matrix["include"][0]["status_number"], PR_NUMBER)

    def test_not_open_pr_is_skipped(self) -> None:
        self._happy()
        self._write_json("view.json", _pr_view(state="CLOSED"))
        self._assert_skipped(self._run_step(self.matrix_script))

    def test_non_agent_branch_is_skipped(self) -> None:
        self._happy()
        self._write_json("view.json", _pr_view(headRefName="docs/fix"))
        self._assert_skipped(self._run_step(self.matrix_script))

    def test_fork_pr_is_skipped(self) -> None:
        self._happy()
        self._write_json(
            "view.json",
            _pr_view(
                isCrossRepository=True,
                headRepository={"name": "example"},
                headRepositoryOwner={"login": "fork-owner"},
            ),
        )
        self._assert_skipped(self._run_step(self.matrix_script))

    def test_mergeable_pr_is_skipped(self) -> None:
        self._happy()
        self._write_json("view.json", _pr_view(mergeable="MERGEABLE"))
        self._assert_skipped(self._run_step(self.matrix_script))

    def test_missing_merge_conflict_label_is_skipped(self) -> None:
        self._happy()
        self._write_json("view.json", _pr_view(labels=[{"name": "needs-human"}]))
        self._assert_skipped(self._run_step(self.matrix_script))

    def test_handoff_cap_is_skipped(self) -> None:
        self._happy()
        self._write_json(
            "comments.json",
            [
                {
                    "body": f"<!-- protobot:fix-handoff --> attempt {n}",
                    "user": {"login": "github-actions[bot]", "type": "Bot"},
                }
                for n in (1, 2, 3)
            ],
        )
        self._assert_skipped(self._run_step(self.matrix_script))

    def test_active_dispatch_run_is_skipped(self) -> None:
        self._happy()
        self._write_json(
            "runs_conflict-dispatch.yaml_in_progress.json",
            [
                {
                    "databaseId": 555555,
                    "displayTitle": "conflict-dispatch #42",
                    "status": "in_progress",
                }
            ],
        )
        self._assert_skipped(self._run_step(self.matrix_script))

    def test_queued_dispatch_run_is_skipped(self) -> None:
        self._happy()
        self._write_json(
            "runs_conflict-dispatch.yaml_queued.json",
            [
                {
                    "databaseId": 555555,
                    "displayTitle": "conflict-dispatch #42",
                    "status": "queued",
                }
            ],
        )
        self._assert_skipped(self._run_step(self.matrix_script))

    def test_dispatch_run_for_a_different_pr_does_not_skip(self) -> None:
        self._happy()
        self._write_json(
            "runs_conflict-dispatch.yaml_in_progress.json",
            [
                {
                    "databaseId": 555555,
                    "displayTitle": "conflict-dispatch #99",
                    "status": "in_progress",
                }
            ],
        )

        result = self._run_step(self.matrix_script)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("matrix=", self._matrix_output())
        self.assertNotIn("::notice::", result.stdout)

    def test_self_run_is_not_counted(self) -> None:
        """The current run carries the probe title; prepare must not skip itself."""
        self._happy()
        for status in ("queued", "in_progress"):
            self._write_json(
                f"runs_conflict-dispatch.yaml_{status}.json",
                [
                    {
                        "databaseId": 987654321,  # GITHUB_RUN_ID from _env
                        "displayTitle": "conflict-dispatch #42",
                        "status": status,
                    }
                ],
            )

        result = self._run_step(self.matrix_script)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("matrix=", self._matrix_output())
        self.assertNotIn("::notice::", result.stdout)

    def test_finished_dispatch_run_does_not_skip(self) -> None:
        # The fake does not filter by --status; the workflow-side jq status
        # check is what keeps a completed run from counting as active.
        self._happy()
        self._write_json(
            "runs_conflict-dispatch.yaml_in_progress.json",
            [
                {
                    "databaseId": 555555,
                    "displayTitle": "conflict-dispatch #42",
                    "status": "completed",
                }
            ],
        )

        result = self._run_step(self.matrix_script)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("matrix=", self._matrix_output())
        self.assertNotIn("::notice::", result.stdout)

    def test_active_fullsend_run_is_skipped(self) -> None:
        self._happy()
        self._write_json("runs_fullsend.yaml_queued.json", [{"status": "queued"}])
        self._assert_skipped(self._run_step(self.matrix_script))

    def test_fullsend_probe_excludes_non_matching_head_branch(self) -> None:
        """Runs on other branches must not suppress dispatch on this branch."""
        self._happy()
        self._write_json(
            "runs_fullsend.yaml_queued.json",
            [{"status": "queued", "head_branch": "agent/other-branch"}],
        )
        self._write_json(
            "runs_fullsend.yaml_in_progress.json",
            [{"status": "in_progress", "head_branch": "agent/other-branch"}],
        )

        result = self._run_step(self.matrix_script)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("matrix=", self._matrix_output())
        self.assertNotIn("::notice::", result.stdout)

    def test_active_fullsend_run_with_matching_branch_is_skipped(self) -> None:
        self._happy()
        self._write_json(
            "runs_fullsend.yaml_queued.json",
            [{"status": "queued", "head_branch": HEAD_REF}],
        )
        self._assert_skipped(self._run_step(self.matrix_script))

    def test_inflight_fullsend_status_comment_is_skipped(self) -> None:
        self._happy()
        self._write_json(
            "comments.json",
            [
                {
                    "body": "<!-- fullsend:agent-status:123456789 -->\n"
                    "🤖 Fix · Started 1:00 PM UTC",
                    "user": {"login": "fullsend-ai[bot]", "type": "Bot"},
                }
            ],
        )

        result = self._run_step(self.matrix_script)

        self._assert_skipped(result)
        self.assertIn("in-flight fullsend run", result.stdout)

    def test_terminal_fullsend_status_comment_does_not_skip(self) -> None:
        self._happy()
        self._write_json(
            "comments.json",
            [
                {
                    "body": "<!-- fullsend:agent-status:123456789 -->\n"
                    "🤖 Fix · Started 1:00 PM UTC\n"
                    "<!-- fullsend:status:terminal -->",
                    "user": {"login": "fullsend-ai[bot]", "type": "Bot"},
                }
            ],
        )

        result = self._run_step(self.matrix_script)

        self._assert_dispatched(result)

    def test_human_authored_status_comment_does_not_skip(self) -> None:
        self._happy()
        self._write_json(
            "comments.json",
            [
                {
                    "body": "<!-- fullsend:agent-status:123456789 -->\n"
                    "🤖 Fix · Started 1:00 PM UTC",
                    "user": {"login": "mallory", "type": "User"},
                }
            ],
        )

        result = self._run_step(self.matrix_script)

        self._assert_dispatched(result)

    def test_invalid_cap_is_skipped(self) -> None:
        self._happy()
        self._assert_skipped(self._run_step(self.matrix_script, FIX_HANDOFF_CAP="abc"))

    def test_cap_above_supported_range_is_skipped(self) -> None:
        self._happy()
        self._assert_skipped(self._run_step(self.matrix_script, FIX_HANDOFF_CAP="1001"))

    def test_view_failure_exits_one(self) -> None:
        self._happy()

        result = self._run_step(self.matrix_script, FAKE_GH_FAIL_VIEW="1")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error::", result.stdout)
        self.assertNotIn("::notice::", result.stdout)
        log = (Path(self._tmp.name) / "gh.log").read_text(encoding="utf-8")
        self.assertEqual(
            len([ln for ln in log.splitlines() if "pr view" in ln]),
            3,
        )

    def test_run_list_failure_is_skipped(self) -> None:
        self._happy()
        self._assert_skipped(
            self._run_step(self.matrix_script, FAKE_GH_FAIL_RUNLIST="1")
        )

    def test_comments_fetch_failure_is_skipped(self) -> None:
        # The single comments fetch feeds both the handoff count and the
        # in-flight status-comment probe; a failure must fail closed.
        self._happy()
        result = self._run_step(self.matrix_script, FAKE_GH_FAIL_COMMENTS="1")
        self._assert_skipped(result)
        self.assertIn("cannot fetch the comments", result.stdout)

    def test_comments_fetch_hits_the_api_exactly_once_at_runtime(self) -> None:
        # Companion to test_comments_are_fetched_once (static regex over the
        # workflow YAML text): this asserts against FAKE_GH_LOG instead, so a
        # duplicate fetch hidden behind a backslash-newline continuation or a
        # variable-built URL -- both invisible to the static regex -- would
        # still be caught (issue #1191).
        self._happy()

        result = self._run_step(self.matrix_script)

        self.assertEqual(result.returncode, 0, result.stderr)
        log = (Path(self._tmp.name) / "gh.log").read_text(encoding="utf-8")
        comment_fetches = [
            ln
            for ln in log.splitlines()
            if ln.startswith("api ") and "/comments?" in ln
        ]
        self.assertEqual(len(comment_fetches), 1, comment_fetches)

    def test_comments_pagination_aggregates_across_pages(self) -> None:
        # scripts/fake_gh.py's --paginate comments support (issue #1191)
        # concatenates each page's JSON array back to back, the same raw
        # stream `gh api --paginate` emits for a real multi-page result.
        # Both consumers of that stream must read every page, not just the
        # first.
        self._write_json("view.json", _pr_view())

        def _rerun() -> subprocess.CompletedProcess[str]:
            # Each prepare run appends a `matrix=` line to GITHUB_OUTPUT;
            # truncate between the multiple runs in this test so each
            # assertion reads only its own run's result.
            self.output.write_text("", encoding="utf-8")
            return self._run_step(self.matrix_script)

        # handoff_count: an empty first page followed by a second page that
        # alone reaches the default cap of 3 -- a single-page fixture could
        # never exercise this, since the decisive comments live on page 2.
        self._write_json(
            "comments_multipage.json",
            [
                [],
                [
                    {
                        "body": f"<!-- protobot:fix-handoff --> attempt {n}",
                        "user": {"login": "github-actions[bot]", "type": "Bot"},
                    }
                    for n in (1, 2, 3)
                ],
            ],
        )
        result = _rerun()
        self._assert_skipped(result)
        self.assertIn("handoff cap of 3 is reached", result.stdout)

        # handoff_count: one handoff comment on each of two pages must stay
        # below the cap when the two pages are summed (`wc -l` over the
        # whole stream). Counting per page and concatenating the digits
        # instead (e.g. `[.[] | select(...)] | length` in place of
        # `wc -l`) would emit "1" then "1"; after the workflow's
        # `${handoff_count//[[:space:]]/}` whitespace strip that reads as
        # the two-digit number 11, wrongly reaching the cap of 3. A
        # single-page fixture cannot exercise this: with one JSON document
        # `jq` only ever emits one line, so the digit-concatenation failure
        # mode never arises.
        self._write_json(
            "comments_multipage.json",
            [
                [
                    {
                        "body": "<!-- protobot:fix-handoff --> attempt 1",
                        "user": {"login": "github-actions[bot]", "type": "Bot"},
                    }
                ],
                [
                    {
                        "body": "<!-- protobot:fix-handoff --> attempt 2",
                        "user": {"login": "github-actions[bot]", "type": "Bot"},
                    }
                ],
            ],
        )
        result = _rerun()
        self._assert_dispatched(result)

        # inflight_count: no handoff comments on either page (so the cap
        # check above cannot mask this probe), and the sole non-terminal
        # Bot status comment lives on the second page only.
        self._write_json(
            "comments_multipage.json",
            [
                [],
                [
                    {
                        "body": "<!-- fullsend:agent-status:123456789 -->\n"
                        "🤖 Fix · Started 1:00 PM UTC",
                        "user": {"login": "fullsend-ai[bot]", "type": "Bot"},
                    }
                ],
            ],
        )
        result = _rerun()
        self._assert_skipped(result)
        self.assertIn("in-flight fullsend run", result.stdout)

        # inflight_count: zero matches on both pages must still dispatch.
        # Counting per page and concatenating the digits instead, two
        # zero-match pages emit "0" then "0"; after whitespace stripping
        # that reads as the string "00", which the workflow's `!= "0"`
        # string comparison treats as non-zero -- a false in-flight
        # positive that only a two-document jq stream can trigger.
        self._write_json("comments_multipage.json", [[], []])
        result = _rerun()
        self._assert_dispatched(result)

    def test_bot_comment_without_agent_status_marker_does_not_skip(self) -> None:
        self._happy()
        self._write_json(
            "comments.json",
            [
                {
                    "body": "🤖 Fix · Started 1:00 PM UTC",
                    "user": {"login": "fullsend-ai[bot]", "type": "Bot"},
                }
            ],
        )

        result = self._run_step(self.matrix_script)

        self._assert_dispatched(result)


class InflightStatusCommentPremiseTest(unittest.TestCase):
    """Premise for the in-flight guard (issue #991).

    The guard only fires when fullsend posts a status comment at run
    start. `.fullsend/config.yaml` sets
    `status_notifications.comment.start`; if a future edit disables it
    again, the guard in the router and in the prepare job silently stops
    matching anything. Pin the premise.
    """

    def test_config_enables_start_status_comments(self) -> None:
        cfg = load(FULLSEND_CONFIG)
        start = cfg["status_notifications"]["comment"]["start"]
        self.assertEqual(start, "enabled")


if __name__ == "__main__":
    unittest.main()
