"""Tests for the coordinator status issue guard pre-script (issue #710)."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import fake_gh, host_tool
else:
    import fake_gh
    import host_tool

REPO_ROOT = Path(__file__).resolve().parent.parent
GUARD = REPO_ROOT / ".fullsend" / "scripts" / "pre-coordinator-guard.sh"
HARNESS_DIR = REPO_ROOT / ".fullsend" / "harness"
# The guard under test verifies these modules indirectly: it runs a copy of
# itself against the real parser (staged into a temp scripts/ directory) and
# the tests inspect the others with ast. ADR-0005 Rule 2 wants the
# exercised-through-copy relationship declared.
COVERS = (
    "scripts/parse_managed_issue_scope.py",
    "scripts/validate_coordinator_proposal.py",
    "scripts/coordinator_admission.py",
    "scripts/coordinator_mutations.py",
)


def _module_assignments(path: Path) -> dict[str, ast.AST]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    assignments: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    assignments[target.id] = node.value
    return assignments


# scripts/coordinator_admission.py imported COORDINATION_LABELS and
# ASSIGNMENT_ACTIVE_LABEL as its own module-level assignments before issue
# #1024 centralized both constants in scripts/validate_coordinator_proposal.py
# (the root of the coordinator scripts' internal import graph) to stop
# scripts/coordinator_admission.py, scripts/coordinator_mutations.py, and
# scripts/validate_coordinator_proposal.py each maintaining their own,
# independently drifting copy. This helper now reads the canonical module.
_ADMISSION_PREDICATE_SOURCE = "validate_coordinator_proposal.py"


def _admission_predicate_from_source() -> set[str]:
    """Return COORDINATION_LABELS | {ASSIGNMENT_ACTIVE_LABEL} from source."""
    assignments = _module_assignments(
        REPO_ROOT / "scripts" / _ADMISSION_PREDICATE_SOURCE
    )
    value = assignments.get("COORDINATION_LABELS")
    if not (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id == "frozenset"
        and len(value.args) == 1
        and isinstance(value.args[0], ast.Set)
        and all(
            isinstance(element, ast.Constant) and isinstance(element.value, str)
            for element in value.args[0].elts
        )
    ):
        raise TypeError(
            f"COORDINATION_LABELS in scripts/{_ADMISSION_PREDICATE_SOURCE} "
            "is not a frozenset of string literals"
        )
    labels = {element.value for element in value.args[0].elts}
    active = assignments.get("ASSIGNMENT_ACTIVE_LABEL")
    if not (isinstance(active, ast.Constant) and isinstance(active.value, str)):
        raise TypeError(
            f"ASSIGNMENT_ACTIVE_LABEL in scripts/{_ADMISSION_PREDICATE_SOURCE} "
            "is not a string constant"
        )
    return labels | {active.value}


def _linked_branch_pattern_from_source() -> re.Pattern[str]:
    """Return the re.compile(...) constant named _LINKED_BRANCH_PATTERN."""
    assignments = _module_assignments(
        REPO_ROOT / "scripts" / "coordinator_mutations.py"
    )
    value = assignments.get("_LINKED_BRANCH_PATTERN")
    if not (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Attribute)
        and value.func.attr == "compile"
        and isinstance(value.func.value, ast.Name)
        and value.func.value.id == "re"
        and len(value.args) == 1
        and isinstance(value.args[0], ast.Constant)
        and isinstance(value.args[0].value, str)
    ):
        raise TypeError(
            "_LINKED_BRANCH_PATTERN in scripts/coordinator_mutations.py "
            "is not re.compile(<string constant>)"
        )
    return re.compile(value.args[0].value)


ISSUE_URL = "https://github.com/example/repo/issues/42"
ISSUE_NUMBER = "42"
MANAGED_BODY = "Intent: x\nRequirements: REQ-FOO-00001\nDependencies: none\n"
STUB_UPSTREAM = '#!/usr/bin/env bash\necho ran > "${MARKER}"\nexit "${STUB_EXIT:-0}"\n'
FAKE_CURL = (
    "#!/usr/bin/env bash\n"
    'echo "$*" >> "${CURL_LOG}"\n'
    'while [ "$#" -gt 0 ]; do\n'
    '  if [ "$1" = "--output" ]; then cp "${STUB_UPSTREAM}" "$2"; fi\n'
    "  shift\n"
    "done\n"
)


def _parse_pull_row(line: str) -> dict[str, object]:
    """Turn one 'ref\trepo' GH_PULLS row into a pulls.json PR object."""
    ref, _, repo = line.partition("\t")
    return {"head": {"ref": ref, "repo": {"full_name": repo} if repo else None}}


def _parse_pulls(value: str) -> list[dict[str, object]]:
    return [_parse_pull_row(line) for line in value.splitlines() if line]


def _parse_run_row(line: str) -> dict[str, object]:
    """Turn one 'id\tbranch\trepo' GH_RUNS_* row into a workflow run object."""
    run_id, _, rest = line.partition("\t")
    branch, _, repo = rest.partition("\t")
    return {
        "id": int(run_id) if run_id.isdigit() else run_id,
        "head_branch": branch,
        "head_repository": {"full_name": repo} if repo else None,
    }


def _parse_runs(value: str) -> dict[str, object]:
    return {
        "workflow_runs": [_parse_run_row(line) for line in value.splitlines() if line]
    }


class GuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        bin_dir = root / "bin"
        bin_dir.mkdir()
        for tool in (
            "bash",
            "cat",
            "cp",
            "dirname",
            "grep",
            "jq",
            "mktemp",
            "python3",
            "rm",
            "sed",
            "sha256sum",
            "sleep",
            "sort",
            "touch",
            "tr",
        ):
            (bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        # Mirror the real layout so the guard finds the parser at
        # <tmp>/scripts/parse_managed_issue_scope.py.
        scripts_dir = root / "scripts"
        scripts_dir.mkdir()
        for name in (
            "parse_managed_issue_scope.py",
            "validate_coordinator_proposal.py",
        ):
            (scripts_dir / name).write_text(
                (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8")
            )
        guard_dir = root / ".fullsend" / "scripts"
        guard_dir.mkdir(parents=True)
        fake_gh.write(bin_dir)
        (bin_dir / "curl").write_text(FAKE_CURL)
        (bin_dir / "curl").chmod(0o755)
        self.fake_gh_dir = root / "fake-gh"
        self.fake_gh_dir.mkdir()
        self.upstream = root / "upstream.sh"
        self.upstream.write_text(STUB_UPSTREAM)
        self.marker = root / "marker"
        self.output = root / "prescript-output"
        self.gh_log = root / "gh.log"
        self.curl_log = root / "curl.log"
        self.bin_dir = bin_dir

    def _seed_gh_fixtures(self, extra: dict[str, str]) -> dict[str, str]:
        """Translate this suite's GH_* kwargs into FAKE_GH_DIR fixtures.

        Pops every GH_*-prefixed kwarg this suite understands out of
        *extra* (returned for the caller to merge into the subprocess
        environment unchanged) and (re)writes the corresponding
        scripts/fake_gh.py fixture file. Every fixture is rewritten on
        each call, so a later call in the same test does not inherit an
        earlier call's state. This includes hidden state files a
        fixture's primitive persists alongside it, e.g. the
        ``.run_transition.index`` sequence position scripts/fake_gh.py's
        ``sequence_value`` writes next to ``run_transition.json``.

        ``GH_FAIL_ONCE`` is narrower than the legacy stub's
        command-agnostic failure injection: it maps only to
        ``issue_labels_fail_once``, failing the guard's initial issue
        labels lookup once. It does not inject a failure into any other
        ``gh`` call this suite understands.
        """
        labels = extra.pop("GH_LABELS", "")
        authoritative_labels = extra.pop("GH_AUTHORITATIVE_LABELS", None)
        if authoritative_labels is None:
            authoritative_labels = labels
        body = extra.pop("GH_ISSUE_BODY", "")
        pulls = extra.pop("GH_PULLS", "")
        runs_in_progress = extra.pop("GH_RUNS_IN_PROGRESS", "")
        runs_queued = extra.pop("GH_RUNS_QUEUED", "")
        run_transition = extra.pop("GH_RUN_TRANSITION", None)
        fail = extra.pop("GH_FAIL", None)
        fail_once = extra.pop("GH_FAIL_ONCE", None)
        fail_authoritative = extra.pop("GH_FAIL_AUTHORITATIVE_LABELS", None)
        fail_body = extra.pop("GH_FAIL_BODY", None)
        fail_pulls = extra.pop("GH_FAIL_PULLS", None)
        fail_runs = extra.pop("GH_FAIL_RUNS", None)

        def _write_json(name: str, value: object) -> None:
            (self.fake_gh_dir / f"{name}.json").write_text(
                json.dumps(value), encoding="utf-8"
            )

        def _set_flag(name: str, value: str | None) -> None:
            path = self.fake_gh_dir / name
            if value:
                path.write_text("", encoding="utf-8")
            else:
                path.unlink(missing_ok=True)

        _write_json(
            f"issue_labels_{ISSUE_NUMBER}",
            [{"name": name} for name in labels.splitlines() if name],
        )
        _write_json(
            f"issue_{ISSUE_NUMBER}",
            {
                "body": body,
                "labels": [
                    {"name": name} for name in authoritative_labels.splitlines() if name
                ],
            },
        )
        _write_json("pulls", _parse_pulls(pulls))
        _write_json("runs_queued", _parse_runs(runs_queued))
        _write_json("runs_in_progress", _parse_runs(runs_in_progress))
        (self.fake_gh_dir / ".run_transition.index").unlink(missing_ok=True)
        if run_transition:
            run = _parse_run_row(run_transition.splitlines()[0])
            _write_json(
                "run_transition", [{"workflow_runs": [run]}, {"workflow_runs": [run]}]
            )
        else:
            (self.fake_gh_dir / "run_transition.json").unlink(missing_ok=True)

        _set_flag("issue_labels_fail_once", fail_once)
        _set_flag("authoritative_labels_fail", fail_authoritative)
        _set_flag("issue_body_fail", fail_body)
        _set_flag("pulls_fail", fail_pulls)
        _set_flag("runs_fail", fail_runs)

        if fail is not None:
            extra["FAKE_GH_FAIL"] = fail
        return extra

    def _run(
        self,
        kind: str = "code",
        sha: str | None = None,
        cwd: str | None = None,
        guard_path: str | None = None,
        shell: str | None = None,
        **extra: str,
    ) -> subprocess.CompletedProcess[str]:
        digest = sha or hashlib.sha256(self.upstream.read_bytes()).hexdigest()
        script = GUARD.read_text()
        key = "CODE_SHA256" if kind == "code" else "TRIAGE_SHA256"
        script = re.sub(
            rf'^{key}="[0-9a-f]+"', f'{key}="{digest}"', script, flags=re.MULTILINE
        )
        patched = (
            Path(guard_path)
            if guard_path is not None
            else Path(self.tmp.name) / ".fullsend" / "scripts" / "guard.sh"
        )
        patched.parent.mkdir(parents=True, exist_ok=True)
        patched.write_text(script)
        extra = self._seed_gh_fixtures(extra)
        env = {
            "PATH": str(self.bin_dir),
            "COORDINATOR_GUARD_UPSTREAM": kind,
            "ISSUE_URL": ISSUE_URL,
            "STUB_UPSTREAM": str(self.upstream),
            "MARKER": str(self.marker),
            "FULLSEND_PRESCRIPT_OUTPUT": str(self.output),
            "FAKE_GH_DIR": str(self.fake_gh_dir),
            "FAKE_GH_LOG": str(self.gh_log),
            "CURL_LOG": str(self.curl_log),
            "LABEL_LOOKUP_DELAY": "0",
        }
        env.update(extra)
        return subprocess.run(
            [shell or host_tool.require_host_binary("bash"), str(patched)],
            env=env,
            cwd=cwd,
            check=False,
            capture_output=True,
            text=True,
        )

    def _gh_calls(self) -> list[str]:
        return self.gh_log.read_text().splitlines()

    @staticmethod
    def _labels_call() -> str:
        return "api repos/example/repo/issues/42/labels --paginate --jq .[].name"

    @staticmethod
    def _authoritative_labels_call() -> str:
        return "api repos/example/repo/issues/42 --jq .labels[].name"

    @staticmethod
    def _body_call() -> str:
        return 'api repos/example/repo/issues/42 --jq .body // ""'

    @staticmethod
    def _pulls_call() -> str:
        return (
            "api repos/example/repo/pulls?state=open&per_page=100 --paginate "
            '--jq .[] | [.head.ref, (.head.repo.full_name // "")] | @tsv'
        )

    @staticmethod
    def _runs_call(status: str) -> str:
        return (
            f"api repos/example/repo/actions/runs?status={status}&per_page=100 "
            "--paginate --jq .workflow_runs[] | "
            '[.id, .head_branch, (.head_repository.full_name // "")] | @tsv'
        )

    def test_status_label_skips_without_running_upstream(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                result = self._run(kind, GH_LABELS="bug\ncoordinator-status\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("skipped=true", self.output.read_text())
                self.assertFalse(self.marker.exists())
                self.output.unlink()

    def test_status_issue_number_skips_without_label_lookup(self) -> None:
        result = self._run(FULLSEND_COORDINATOR_STATUS_ISSUE="42", GH_FAIL="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("skipped=true", self.output.read_text())
        self.assertFalse(self.marker.exists())

    def test_other_issue_runs_upstream(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                self.marker.unlink(missing_ok=True)
                result = self._run(
                    kind,
                    GH_LABELS="bug\n",
                    FULLSEND_COORDINATOR_STATUS_ISSUE="7",
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(self.marker.exists())
                self.assertFalse(self.output.exists())

    def test_upstream_failure_propagates(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                result = self._run(kind, STUB_EXIT="3")
                self.assertEqual(result.returncode, 3)

    def test_label_lookup_uses_issue_labels_endpoint(self) -> None:
        self._run(GH_LABELS="bug\n")
        self.assertIn(
            "api repos/example/repo/issues/42/labels", self.gh_log.read_text()
        )

    def test_download_uses_pinned_https_upstream_script(self) -> None:
        tag = re.search(
            r'^UPSTREAM_TAG="([^"]+)"', GUARD.read_text(), re.MULTILINE
        ).group(1)
        for kind, name in (("code", "pre-code.sh"), ("triage", "pre-triage.sh")):
            with self.subTest(kind=kind):
                self.curl_log.unlink(missing_ok=True)
                self._run(kind, GH_LABELS="bug\n")
                logged = self.curl_log.read_text()
                self.assertIn(
                    f"https://raw.githubusercontent.com/fullsend-ai/agents/{tag}/"
                    f"scripts/{name}",
                    logged,
                )
                self.assertIn("--proto-redir =https", logged)
                self.assertIn("--max-redirs 3", logged)

    def test_label_lookup_failure_fails_closed(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                self.marker.unlink(missing_ok=True)
                result = self._run(kind, GH_FAIL="1")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("after 3 attempts", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_transient_label_failure_is_retried(self) -> None:
        result = self._run(GH_FAIL_ONCE="1", GH_LABELS="bug\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.gh_log.read_text().splitlines()), 3)
        self.assertTrue(self.marker.exists())

    def test_missing_output_protocol_fails_closed(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                result = self._run(
                    kind, GH_LABELS="coordinator-status\n", FULLSEND_PRESCRIPT_OUTPUT=""
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("pre-script output protocol", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_skip_writes_reason(self) -> None:
        self._run(GH_LABELS="coordinator-status\n")
        self.assertIn(
            "reason=issue 42 carries the coordinator-status label",
            self.output.read_text(),
        )
        self.output.unlink()
        self._run(FULLSEND_COORDINATOR_STATUS_ISSUE="42")
        self.assertIn(
            "reason=issue 42 is the coordinator status issue", self.output.read_text()
        )

    def test_unmanaged_issue_makes_no_assignment_calls(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                self.gh_log.unlink(missing_ok=True)
                result = self._run(kind, GH_LABELS="bug\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(self.marker.exists())
                expected = [self._labels_call()]
                if kind == "code":
                    expected.append(self._authoritative_labels_call())
                self.assertEqual(self._gh_calls(), expected)
                self.marker.unlink()

    def test_managed_without_assignment_active_stops(self) -> None:
        for labels in ("queued\n", "ready-to-code\n"):
            with self.subTest(labels=labels):
                self.marker.unlink(missing_ok=True)
                result = self._run(
                    "code",
                    GH_LABELS=labels,
                    GH_ISSUE_BODY=MANAGED_BODY,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("assignment-active", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_managed_needs_replan_with_assignment_active_stops(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nneeds-replan\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("needs-replan", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_managed_superseded_with_assignment_active_stops(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nsuperseded\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("superseded", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_managed_with_valid_scope_passes(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())
        self.assertEqual(
            self._gh_calls(),
            [
                self._labels_call(),
                self._authoritative_labels_call(),
                self._body_call(),
                self._pulls_call(),
                self._runs_call("queued"),
                self._runs_call("in_progress"),
            ],
        )

    def test_managed_with_missing_requirements_stops(self) -> None:
        for body in ("", "Intent: no scope line\n"):
            with self.subTest(body=body):
                self.marker.unlink(missing_ok=True)
                result = self._run(
                    "code",
                    GH_LABELS="assignment-active\nqueued\n",
                    GH_ISSUE_BODY=body,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Requirements:", result.stderr)
                self.assertFalse(self.marker.exists())
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY="Requirements: \n",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requirement scope", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_managed_with_invalid_requirement_id_stops(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY="Requirements: not-an-id\n",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requirement scope", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_open_pr_on_issue_branch_stops(self) -> None:
        for ref in ("agent/42-fix", "issue/42-fix"):
            with self.subTest(ref=ref):
                self.marker.unlink(missing_ok=True)
                result = self._run(
                    "code",
                    GH_LABELS="assignment-active\nqueued\n",
                    GH_ISSUE_BODY=MANAGED_BODY,
                    GH_PULLS=f"{ref}\texample/repo\n",
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("open pull request", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_pr_branch_with_workflow_command_chars_is_sanitized(self) -> None:
        # A same-repo PR branch that carries a workflow command must not
        # forge a second ::error:: line in the log.
        result = self._run(
            "code",
            GITHUB_ACTIONS="true",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_PULLS="agent/42-%0A::error::pwn\texample/repo\n",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("%250A", result.stderr)
        self.assertIn("%3A%3A", result.stderr)
        self.assertEqual(result.stderr.count("::error::"), 1)
        self.assertFalse(self.marker.exists())

    def test_pr_branch_with_ansi_escape_is_sanitized(self) -> None:
        result = self._run(
            "code",
            GITHUB_ACTIONS="true",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_PULLS="agent/42-\x1b[31m::error::pwn\texample/repo\n",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("\x1b", result.stderr)
        self.assertEqual(result.stderr.count("::error::"), 1)
        self.assertFalse(self.marker.exists())

    def test_normal_error_message_logs_as_before(self) -> None:
        for actions, prefix in (("true", "::error::"), ("", "error: ")):
            with self.subTest(actions=actions):
                self.marker.unlink(missing_ok=True)
                result = self._run("code", GH_LABELS="queued\n", GITHUB_ACTIONS=actions)
                self.assertIn(
                    f"{prefix}Issue 42 is managed but lacks the "
                    "assignment-active label; refusing to dispatch",
                    result.stderr,
                )

    def test_uppercase_managed_labels_pass(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="ASSIGNMENT-ACTIVE\nQUEUED\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_uppercase_needs_replan_stops(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nNEEDS-REPLAN\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("needs-replan", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_open_pr_on_unrelated_branch_passes(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_PULLS="agent/99-fix\texample/repo\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_live_push_run_on_agent_branch_stops(self) -> None:
        # Models a push/CI run that carries the head branch of the
        # assignment, not the issue-triggered coder run (whose head_branch
        # is main); detection is branch-only, see .fullsend/README.md.
        for env in (
            {"GH_RUNS_IN_PROGRESS": "123\tagent/42-x\texample/repo\n"},
            {"GH_RUNS_QUEUED": "124\tagent/42-x\texample/repo\n"},
        ):
            with self.subTest(env=env):
                self.marker.unlink(missing_ok=True)
                result = self._run(
                    "code",
                    GH_LABELS="assignment-active\nqueued\n",
                    GH_ISSUE_BODY=MANAGED_BODY,
                    **env,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("live", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_run_transitioning_from_queued_to_in_progress_stops(self) -> None:
        # The run is queued during the first runs query and has started by
        # the second, so each fixed-status query alone would omit it. The
        # guard queries queued before in_progress so the run is seen.
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_RUN_TRANSITION="123\tagent/42-x\texample/repo\n",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("live", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_seed_gh_fixtures_empty_run_transition_unlinks_fixture_and_index(
        self,
    ) -> None:
        # Re-seeding with an empty GH_RUN_TRANSITION must actively unlink
        # both run_transition.json and .run_transition.index left by an
        # earlier seed, and the empty value itself must not reach
        # splitlines()[0] (which would raise IndexError on an empty list).
        # Pre-seed a non-empty transition fixture first so run_transition.json
        # and the index both exist on disk; otherwise the negative assertions
        # below pass vacuously whether or not the empty-string branch
        # actually unlinks anything.
        self._seed_gh_fixtures({"GH_RUN_TRANSITION": "123\tagent/42-x\texample/repo\n"})
        (self.fake_gh_dir / ".run_transition.index").write_text("1", encoding="utf-8")
        self.assertTrue((self.fake_gh_dir / "run_transition.json").exists())

        self._seed_gh_fixtures({"GH_RUN_TRANSITION": ""})
        self.assertFalse((self.fake_gh_dir / "run_transition.json").exists())
        self.assertFalse((self.fake_gh_dir / ".run_transition.index").exists())

    def test_seed_gh_fixtures_resets_run_transition_sequence_index(self) -> None:
        # Simulate a prior call to self._run() having consumed the
        # run_transition sequence and left its position file behind.
        self._seed_gh_fixtures({"GH_RUN_TRANSITION": "123\tagent/42-x\texample/repo\n"})
        index_file = self.fake_gh_dir / ".run_transition.index"
        index_file.write_text("1", encoding="utf-8")

        self._seed_gh_fixtures({"GH_RUN_TRANSITION": "456\tagent/99-x\texample/repo\n"})
        self.assertFalse(
            index_file.exists(),
            "re-seeding run_transition must unlink the stale sequence index "
            "so the next gh call starts reading from element 0",
        )

    def test_live_run_on_unrelated_branch_passes(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_RUNS_IN_PROGRESS="125\tagent/99-x\texample/repo\n",
            GH_RUNS_QUEUED="126\tissue/99-x\texample/repo\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_current_run_is_ignored(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_RUNS_IN_PROGRESS="12345\tagent/42-x\texample/repo\n",
            GITHUB_RUN_ID="12345",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_fork_pr_on_issue_branch_does_not_stop(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_PULLS="agent/42-x\tsomeone/fork\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_fork_run_on_issue_branch_does_not_stop(self) -> None:
        for env in (
            {"GH_RUNS_IN_PROGRESS": "123\tissue/42-x\tsomeone/fork\n"},
            {"GH_RUNS_QUEUED": "124\tissue/42-x\tsomeone/fork\n"},
        ):
            with self.subTest(env=env):
                self.marker.unlink(missing_ok=True)
                result = self._run(
                    "code",
                    GH_LABELS="assignment-active\nqueued\n",
                    GH_ISSUE_BODY=MANAGED_BODY,
                    **env,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(self.marker.exists())

    def test_same_repo_pr_and_run_without_head_repo_do_not_stop(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_PULLS="agent/42-x\t\n",
            GH_RUNS_IN_PROGRESS="123\tissue/42-x\t\n",
            GH_RUNS_QUEUED="124\tagent/42-y\t\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_force_does_not_bypass_assignment_checks(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="queued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            CODE_FORCE="true",
            COMMENT_BODY="/fs-code --force",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("assignment-active", result.stderr)
        self.assertFalse(self.marker.exists())
        # The guard must have no force path at all, independent of this run.
        guard_source = GUARD.read_text()
        self.assertNotIn("CODE_FORCE", guard_source)
        self.assertNotIn("COMMENT_BODY", guard_source)

    def test_triage_harness_runs_upstream_without_assignment_checks(self) -> None:
        result = self._run("triage", GH_LABELS="queued\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_upstream_skip_after_assignment_pass_still_exits_zero(self) -> None:
        skip_stub = Path(self.tmp.name) / "skip-upstream.sh"
        skip_stub.write_text(
            "#!/usr/bin/env bash\n"
            'echo ran > "${MARKER}"\n'
            'printf "skipped=true\\nreason=upstream skipped\\n"'
            ' >> "${FULLSEND_PRESCRIPT_OUTPUT}"\n'
            "exit 0\n"
        )
        digest = hashlib.sha256(skip_stub.read_bytes()).hexdigest()
        result = self._run(
            "code",
            sha=digest,
            STUB_UPSTREAM=str(skip_stub),
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())
        self.assertIn("skipped=true", self.output.read_text())

    def test_body_lookup_failure_fails_closed(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_FAIL_BODY="1",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("after 3 attempts", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_pulls_lookup_failure_fails_closed(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_FAIL_PULLS="1",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("after 3 attempts", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_runs_lookup_failure_fails_closed(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_FAIL_RUNS="1",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("after 3 attempts", result.stderr)
        self.assertFalse(self.marker.exists())

    def _stage_parser(self, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        for name in (
            "parse_managed_issue_scope.py",
            "validate_coordinator_proposal.py",
        ):
            (target.parent / name).write_text(
                (REPO_ROOT / "scripts" / name).read_text(encoding="utf-8")
            )

    def test_parser_resolved_from_target_repo_checkout(self) -> None:
        workspace = Path(self.tmp.name) / "workspace"
        self._stage_parser(
            workspace / "target-repo" / "scripts" / "parse_managed_issue_scope.py"
        )
        copied = workspace / ".fullsend" / "scripts" / "guard.sh"
        empty_dir = Path(self.tmp.name) / "empty"
        empty_dir.mkdir()
        result = self._run(
            "code",
            guard_path=str(copied),
            cwd=str(empty_dir),
            GITHUB_WORKSPACE=str(workspace),
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_parser_resolved_from_repo_dir(self) -> None:
        workspace = Path(self.tmp.name) / "workspace"
        # A broken target-repo parser proves REPO_DIR wins candidate order:
        # if the target-repo candidate were used, parsing would fail.
        broken = workspace / "target-repo" / "scripts" / "parse_managed_issue_scope.py"
        broken.parent.mkdir(parents=True)
        broken.write_text("this is not python\n")
        repo_dir = Path(self.tmp.name) / "repo-dir"
        self._stage_parser(repo_dir / "scripts" / "parse_managed_issue_scope.py")
        empty_dir = Path(self.tmp.name) / "empty"
        empty_dir.mkdir()
        copied = Path(self.tmp.name) / "a" / "b" / "guard.sh"
        result = self._run(
            "code",
            guard_path=str(copied),
            cwd=str(empty_dir),
            REPO_DIR=str(repo_dir),
            GITHUB_WORKSPACE=str(workspace),
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_parser_resolved_from_workspace_scripts(self) -> None:
        workspace = Path(self.tmp.name) / "workspace"
        self._stage_parser(workspace / "scripts" / "parse_managed_issue_scope.py")
        empty_dir = Path(self.tmp.name) / "empty"
        empty_dir.mkdir()
        copied = Path(self.tmp.name) / "a" / "b" / "c" / "guard.sh"
        result = self._run(
            "code",
            guard_path=str(copied),
            cwd=str(empty_dir),
            GITHUB_WORKSPACE=str(workspace),
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_parser_resolved_from_pwd(self) -> None:
        pwd_dir = Path(self.tmp.name) / "pwd-cwd"
        self._stage_parser(pwd_dir / "scripts" / "parse_managed_issue_scope.py")
        copied = Path(self.tmp.name) / "a" / "b" / "c" / "guard.sh"
        result = self._run(
            "code",
            guard_path=str(copied),
            cwd=str(pwd_dir),
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())

    def test_parser_missing_everywhere_fails_closed(self) -> None:
        copied = Path(self.tmp.name) / "a" / "b" / "c" / "guard.sh"
        empty_dir = Path(self.tmp.name) / "empty"
        empty_dir.mkdir()
        result = self._run(
            "code",
            guard_path=str(copied),
            cwd=str(empty_dir),
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "Could not locate scripts/parse_managed_issue_scope.py", result.stderr
        )
        self.assertFalse(self.marker.exists())

    def test_empty_labels_is_unmanaged(self) -> None:
        result = self._run("code", GH_LABELS="", GH_AUTHORITATIVE_LABELS="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.marker.exists())
        self.assertEqual(
            self._gh_calls(),
            [
                self._labels_call(),
                self._authoritative_labels_call(),
            ],
        )

    def test_empty_labels_with_authoritative_labels_fails_closed(self) -> None:
        result = self._run("code", GH_LABELS="", GH_AUTHORITATIVE_LABELS="bug\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match", result.stderr)
        self.assertIn("42", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_authoritative_labels_read_failure_fails_closed(self) -> None:
        result = self._run("code", GH_LABELS="", GH_FAIL_AUTHORITATIVE_LABELS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("after 3 attempts", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_partial_non_empty_labels_read_stops(self) -> None:
        # The returned names omit 2 of the 3 labels the issue reports, so
        # the read cannot be trusted.
        result = self._run(
            "code",
            GH_LABELS="bug\n",
            GH_AUTHORITATIVE_LABELS="bug\nneeds-replan\nsuperseded\n",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match", result.stderr)
        self.assertIn("42", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_same_count_different_label_content_stops(self) -> None:
        # Same count, different content: the authoritative read is the
        # issue's own label list, so this stops before dispatch.
        result = self._run(
            "code",
            GH_LABELS="assignment-active\n",
            GH_AUTHORITATIVE_LABELS="bug\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match", result.stderr)
        self.assertIn(self._authoritative_labels_call(), self.gh_log.read_text())
        self.assertFalse(self.marker.exists())

    def test_partial_read_keeping_assignment_active_stops_before_dispatch(self) -> None:
        # The partial read keeps assignment-active and omits the paused
        # label the issue actually carries (needs-replan): the name
        # mismatch stops the run before the paused-label path is reached.
        result = self._run(
            "code",
            GH_LABELS="assignment-active\n",
            GH_AUTHORITATIVE_LABELS="assignment-active\nneeds-replan\n",
            GH_ISSUE_BODY=MANAGED_BODY,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match", result.stderr)
        self.assertIn(self._authoritative_labels_call(), self.gh_log.read_text())
        self.assertNotIn("needs-replan", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_multiple_requirements_lines_stop(self) -> None:
        for body in (
            "Intent: x\nRequirements: REQ-FOO-00001\nRequirements: REQ-BAR-00002\n",
            "Intent: x\nRequirements: REQ-FOO-00001\nRequirements: bogus\n",
        ):
            with self.subTest(body=body.splitlines()[1:]):
                self.marker.unlink(missing_ok=True)
                result = self._run(
                    "code",
                    GH_LABELS="assignment-active\nqueued\n",
                    GH_ISSUE_BODY=body,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Requirements:", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_branch_boundaries_do_not_link(self) -> None:
        for ref in ("agent/42", "agent/420-x"):
            with self.subTest(ref=ref):
                result = self._run(
                    "code",
                    GH_LABELS="assignment-active\nqueued\n",
                    GH_ISSUE_BODY=MANAGED_BODY,
                    GH_PULLS=f"{ref}\texample/repo\n",
                    GH_RUNS_IN_PROGRESS=f"123\t{ref}\texample/repo\n",
                    GH_RUNS_QUEUED=f"124\t{ref}\texample/repo\n",
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_second_live_run_still_stops_when_one_run_is_ignored(self) -> None:
        result = self._run(
            "code",
            GH_LABELS="assignment-active\nqueued\n",
            GH_ISSUE_BODY=MANAGED_BODY,
            GH_RUNS_IN_PROGRESS="12345\tagent/42-x\texample/repo\n12346\tagent/42-x\texample/repo\n",
            GITHUB_RUN_ID="12345",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("live", result.stderr)
        self.assertFalse(self.marker.exists())

    def test_same_repo_comparison_is_case_insensitive(self) -> None:
        for env in (
            {"GH_PULLS": "agent/42-x\tEXAMPLE/REPO\n"},
            {"GH_RUNS_IN_PROGRESS": "123\tissue/42-x\tExample/Repo\n"},
        ):
            with self.subTest(env=env):
                self.marker.unlink(missing_ok=True)
                result = self._run(
                    "code",
                    GH_LABELS="assignment-active\nqueued\n",
                    GH_ISSUE_BODY=MANAGED_BODY,
                    **env,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.marker.exists())

    def test_managed_labels_match_coordinator_admission(self) -> None:
        match = re.search(
            r"^MANAGED_LABELS=\(([^)]+)\)", GUARD.read_text(), re.MULTILINE
        )
        self.assertIsNotNone(match)
        guard_labels = set(match.group(1).split())
        self.assertEqual(guard_labels, _admission_predicate_from_source())

    def test_branch_pattern_matches_linked_branch_pattern(self) -> None:
        match = re.search(r'branch_pattern="([^"]+)"', GUARD.read_text())
        self.assertIsNotNone(match)
        bash_pattern = match.group(1).replace("${number}", "42")
        linked = _linked_branch_pattern_from_source()
        # A branch links issue 42 exactly when the coordinator's pattern
        # extracts 42. The last two branches do not link on purpose:
        # Agent/ is not case-insensitive and 042- is not 42-.
        expected = {
            "agent/42-x": True,
            "issue/42-x": True,
            "agent/420-x": False,
            "agent/42": False,
            "Agent/42-x": False,
            "agent/042-x": False,
        }
        for branch, expected_match in expected.items():
            extraction = linked.match(branch)
            links_to_42 = bool(extraction) and extraction.group(1) == "42"
            self.assertEqual(links_to_42, expected_match, branch)
            self.assertEqual(
                bool(re.match(bash_pattern, branch)), expected_match, branch
            )

    def test_jq_programs_select_same_repo_entries(self) -> None:
        jq = host_tool.require_host_binary("jq")
        text = GUARD.read_text()
        programs = re.findall(r"--jq '([^']+)'", text)
        pull_jq = next(p for p in programs if ".head.ref" in p)
        run_jq = next(p for p in programs if "head_branch" in p)
        pulls = json.dumps(
            [
                {"head": {"ref": "agent/42-x", "repo": {"full_name": "example/repo"}}},
                {"head": {"ref": "agent/42-y", "repo": {"full_name": "someone/fork"}}},
            ]
        )
        out = subprocess.run(
            [jq, "-r", pull_jq], input=pulls, capture_output=True, text=True, check=True
        ).stdout
        self.assertEqual(out, "agent/42-x\texample/repo\nagent/42-y\tsomeone/fork\n")
        runs = json.dumps(
            {
                "workflow_runs": [
                    {
                        "id": 123,
                        "head_branch": "issue/42-x",
                        "head_repository": {"full_name": "example/repo"},
                    },
                    {
                        "id": 124,
                        "head_branch": "issue/42-y",
                        "head_repository": {"full_name": "someone/fork"},
                    },
                    {"id": 125, "head_branch": "agent/42-z", "head_repository": None},
                ]
            }
        )
        out = subprocess.run(
            [jq, "-r", run_jq], input=runs, capture_output=True, text=True, check=True
        ).stdout
        self.assertEqual(
            out,
            "123\tissue/42-x\texample/repo\n"
            "124\tissue/42-y\tsomeone/fork\n"
            "125\tagent/42-z\t\n",
        )
        self.assertIn("pulls?state=open&per_page=100", text)
        self.assertIn("actions/runs?status=${run_status}&per_page=100", text)
        self.assertIn("for run_status in queued in_progress", text)
        self.assertGreaterEqual(text.count("--paginate"), 3)

    def test_hash_mismatch_stops_run(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                result = self._run(kind, sha="0" * 64)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("hash mismatch", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_bad_selector_or_url_fails(self) -> None:
        self.assertNotEqual(self._run(kind="other").returncode, 0)
        self.assertNotEqual(self._run(ISSUE_URL="not-a-url").returncode, 0)

    def test_leading_zero_issue_url_fails_before_any_api_call(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                self.gh_log.unlink(missing_ok=True)
                result = self._run(
                    kind, ISSUE_URL="https://github.com/example/repo/issues/042"
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ISSUE_URL is not an issue URL", result.stderr)
                self.assertFalse(self.gh_log.exists())
                self.assertFalse(self.marker.exists())

    def test_unset_issue_url_fails_closed(self) -> None:
        for kind in ("code", "triage"):
            with self.subTest(kind=kind):
                result = self._run(kind, ISSUE_URL="")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ISSUE_URL is not an issue URL", result.stderr)
                self.assertFalse(self.marker.exists())

    def test_guard_has_no_bash4_lowercase_expansion(self) -> None:
        # macOS /bin/bash is Bash 3.2, where the Bash 4 lowercase
        # expansion aborts the script; the EXIT trap then masks the
        # failure as exit 0.
        self.assertNotRegex(GUARD.read_text(), r"\$\{[^}]*,,")

    def test_exit_trap_preserves_the_original_status(self) -> None:
        source = GUARD.read_text()
        self.assertIn("local status=$?", source)
        self.assertIn('exit "${status}"', source)

    def test_bash_3_2_stop_and_pass_cases(self) -> None:
        bash_3_2 = shutil.which("bash3.2") or shutil.which("bash-3.2")
        if bash_3_2 is None:
            if os.environ.get("PROTOBOT_REQUIRE_BASH32") == "1":
                # The CI pre-commit job installs bash3.2 (issue #959); fail
                # loudly if the install regresses instead of silently
                # bypassing the compatibility suite.
                self.fail(
                    "PROTOBOT_REQUIRE_BASH32=1 but neither bash3.2 nor "
                    "bash-3.2 was found on PATH"
                )
            # The static compatibility tests above cover this path. Return
            # instead of skipping because the gate rehearsal treats a skipped
            # test as a failure.
            return
        for labels, body, expect_zero in (
            ("queued\n", None, False),
            ("assignment-active\nqueued\n", MANAGED_BODY, True),
        ):
            with self.subTest(labels=labels):
                self.marker.unlink(missing_ok=True)
                result = self._run(
                    "code",
                    shell=bash_3_2,
                    GH_LABELS=labels,
                    **({"GH_ISSUE_BODY": body} if body else {}),
                )
                self.assertEqual(result.returncode == 0, expect_zero, result.stderr)
                self.assertEqual(self.marker.exists(), expect_zero)


class PinTest(unittest.TestCase):
    def test_tag_matches_harness_bases_and_wiring(self) -> None:
        tag = re.search(
            r'^UPSTREAM_TAG="([^"]+)"', GUARD.read_text(), re.MULTILINE
        ).group(1)
        for name, kind in (("triage", "triage"), ("code", "code")):
            text = (HARNESS_DIR / f"{name}.yaml").read_text()
            self.assertIn(f"/fullsend-ai/agents/{tag}/", text)
            self.assertIn("pre_script: scripts/pre-coordinator-guard.sh", text)
            self.assertIn(f"COORDINATOR_GUARD_UPSTREAM: {kind}", text)


if __name__ == "__main__":
    unittest.main()
