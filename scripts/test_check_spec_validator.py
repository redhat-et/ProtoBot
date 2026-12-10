from __future__ import annotations

import contextlib
import io
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from scripts import check_spec_validator as checker
    from scripts import ci
    from scripts import select_comparison_base as selector
else:
    import check_spec_validator as checker
    import select_comparison_base as selector

    import ci

REAL_REPO = Path(__file__).resolve().parent.parent

_REQUIREMENT = """---
id: REQ-CLI-00001
type: event-driven
text: >-
  When a contributor requests a specification check, the CLI shall
  validate the registered artifacts and structured records.
applies_to:
  interfaces:
    - protobot-cli
relationships: []
status: active
"""

_INTERFACE = """---
name: protobot-cli
kind: cli
description: >-
  Command-line interface for specification validation.
"""

_NO_SHALL = _REQUIREMENT.replace(
    "the CLI shall\n  validate", "the CLI will\n  validate"
)
_REWORDED = _REQUIREMENT.replace("validate the registered", "check the registered")

# Issue #972's single-PR-repairability audit: a genuine wording
# correction must retire the superseded requirement and introduce its
# replacement in the same change, not rewrite approved text in place.
_REQUIREMENT_RETIRED = _REQUIREMENT.replace(
    "relationships: []\nstatus: active", "relationships: []\nstatus: retired"
)
_SUPERSEDING_REQUIREMENT = """---
id: REQ-CLI-00002
type: event-driven
text: >-
  When a contributor requests a specification check, the CLI shall
  check the registered artifacts and structured records.
applies_to:
  interfaces:
    - protobot-cli
relationships:
  - type: supersedes
    target: REQ-CLI-00001
status: active
"""


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _make_repo(root: Path) -> Path:
    """Create a git repo on ``main`` holding a valid spec and the validator."""
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "spec" / "requirements").mkdir(parents=True)
    (repo / "spec" / "interfaces").mkdir(parents=True)
    (repo / "spec" / "requirements" / "REQ-CLI-00001.yaml").write_text(_REQUIREMENT)
    (repo / "spec" / "interfaces" / "protobot-cli.yaml").write_text(_INTERFACE)
    shutil.copytree(REAL_REPO / "validator", repo / "validator")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "initial")
    return repo


def _make_scratch_repo(root: Path) -> Path:
    """Create a git repo on ``trunk`` with one commit and no spec tree."""
    repo = root / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "trunk")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "a.txt").write_text("a")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "one")
    return repo


def _run_check(repo: Path, env: dict[str, str] | None = None) -> tuple[int, str]:
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        rc = checker.check(repo, env if env is not None else {})
    return rc, err.getvalue()


def _assert_ci_missing_base_message(
    test: unittest.TestCase, err: str, repo: Path, env: dict[str, str]
) -> None:
    """Assert *err* carries the CI missing-base diagnostic built for *env*.

    ``check`` builds the diagnostic from the repository and the
    environment of the run, so the first assertion proves the printed
    message matches those inputs. The remaining assertions pin the
    required statements, so a wording change in the builder fails
    here instead of passing unnoticed.
    """
    test.assertIn(checker.build_ci_missing_base_message(repo, env), err)
    test.assertIn("no comparison base resolved in CI", err)
    test.assertIn("Refusing to compare the working tree with HEAD", err)
    test.assertIn("GITHUB_BASE_REF and default-branch refs are ignored in CI", err)


@unittest.skipUnless(shutil.which("go") and shutil.which("git"), "go and git required")
class CheckEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ok, message = checker.build_validator(Path(tmp) / "validator", REAL_REPO)
        if not ok:
            raise unittest.SkipTest(f"validator cannot be built offline: {message}")

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = _make_repo(Path(tmp.name))
        self.req = self.repo / "spec" / "requirements" / "REQ-CLI-00001.yaml"

    def test_valid_spec_passes_quietly(self) -> None:
        """Pass with no output when the specification is valid."""
        rc, err = _run_check(self.repo)
        self.assertEqual(0, rc, err)
        self.assertEqual("", err)

    def test_invalid_spec_fails_with_diagnostic_and_path(self) -> None:
        """Fail with the diagnostic code and record path for an invalid record."""
        self.req.write_text(_NO_SHALL)
        rc, err = _run_check(self.repo)
        self.assertEqual(1, rc)
        self.assertIn("spec validator failed", err)
        self.assertIn("ears.shall_count", err)
        self.assertIn("REQ-CLI-00001.yaml", err)

    def test_reworded_text_fails_against_default_base(self) -> None:
        """Fail when requirement text changes relative to the default base."""
        self.req.write_text(_REWORDED)
        rc, err = _run_check(self.repo)
        self.assertEqual(1, rc)
        self.assertIn("requirement.text_immutable", err)

    def test_deleted_record_fails(self) -> None:
        """Fail with a diagnostic naming the record when it is deleted."""
        self.req.unlink()
        rc, err = _run_check(self.repo)
        self.assertEqual(1, rc)
        self.assertIn("requirement.deleted", err)
        self.assertIn("REQ-CLI-00001", err)

    def test_supersession_repair_passes_against_previous_tip(self) -> None:
        """A supersede-and-retire repair passes on the push-to-main base.

        Rehearses issue #972's single-PR-repairability audit for the
        base-anchored ``requirement.text_immutable`` check: an in-place
        wording fix fails (``test_reworded_text_fails_against_default_base``
        above), but retiring the superseded requirement and introducing
        its replacement in the same commit passes, including against
        the exact previous tip the push-to-``main`` CI path compares
        against (``PUSH_BEFORE_SHA``, modeled here with
        ``PROTOBOT_VALIDATOR_BASE``).
        """
        previous_tip = _git(self.repo, "rev-parse", "HEAD")
        self.req.write_text(_REQUIREMENT_RETIRED)
        superseding = self.repo / "spec" / "requirements" / "REQ-CLI-00002.yaml"
        superseding.write_text(_SUPERSEDING_REQUIREMENT)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "supersede REQ-CLI-00001")

        rc, err = _run_check(self.repo, {checker.BASE_ENV: previous_tip})
        self.assertEqual(0, rc, err)

    def test_feature_branch_compares_against_merge_base(self) -> None:
        """Compare a feature branch against its merge base with the default branch."""
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self.req.write_text(_REWORDED)
        _git(self.repo, "commit", "-q", "-am", "reword")
        rc, err = _run_check(self.repo)
        self.assertEqual(1, rc)
        self.assertIn("requirement.text_immutable", err)

    def test_base_override_is_honoured(self) -> None:
        """Use the revision named by the base override variable."""
        self.req.write_text(_REWORDED)
        _git(self.repo, "commit", "-q", "-am", "reword")
        rc, _ = _run_check(self.repo, {checker.BASE_ENV: "HEAD"})
        self.assertEqual(0, rc)
        rc, _ = _run_check(self.repo, {checker.BASE_ENV: "HEAD^{commit}"})
        self.assertEqual(0, rc)
        rc, err = _run_check(self.repo, {checker.BASE_ENV: "HEAD~1"})
        self.assertEqual(1, rc)
        self.assertIn("requirement.text_immutable", err)
        rc, err = _run_check(self.repo, {checker.BASE_ENV: "HEAD^"})
        self.assertEqual(1, rc)
        self.assertIn("requirement.text_immutable", err)

    def test_option_like_override_is_rejected(self) -> None:
        """Reject an override such as ``-h`` or path smuggling instead of passing it."""
        self.req.write_text(_NO_SHALL)
        for value in ("-h", "--help", "main:.git/config"):
            rc, err = _run_check(self.repo, {checker.BASE_ENV: value})
            self.assertEqual(1, rc, value)
            self.assertIn("must not start with", err)

    def test_ci_missing_base_fails_closed(self) -> None:
        """Fail closed, naming the missing inputs, when CI has no base.

        Outside CI the same unresolved-base condition still falls back
        to comparing the tree with HEAD and only prints a note, so the
        local pre-commit hook is not blocked when a developer's clone
        lacks a default-branch ref.
        """
        _git(self.repo, "branch", "-m", "trunk")
        rc, err = _run_check(self.repo, {"CI": "true"})
        self.assertEqual(1, rc)
        _assert_ci_missing_base_message(self, err, self.repo, {"CI": "true"})
        rc, err = _run_check(self.repo, {})
        self.assertEqual(0, rc, err)
        self.assertIn(checker.FALLBACK_NOTE, err)

    def test_ci_event_base_excludes_later_base_commits(self) -> None:
        """Compare a pull request under CI against the event's fork point.

        ``trunk`` advances after the branch diverges. The event base
        stays at the fork point, so the record that ``trunk`` added
        must not enter the comparison and the unaffected pull request
        passes. The default branch is named ``trunk``, so no
        default-branch candidate resolves and the event base is the
        only resolvable input.
        """
        _git(self.repo, "branch", "-m", "trunk")
        fork_point = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "feature")
        (self.repo / "notes.txt").write_text("harmless")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "harmless change")
        _git(self.repo, "checkout", "-q", "trunk")
        record = self.repo / "spec" / "requirements" / "REQ-CLI-00002.yaml"
        record.write_text(_REQUIREMENT.replace("REQ-CLI-00001", "REQ-CLI-00002"))
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "add record on trunk")
        _git(self.repo, "checkout", "-q", "feature")
        env = {
            "CI": "true",
            "GITHUB_EVENT_NAME": "pull_request",
            "PULL_REQUEST_BASE_SHA": fork_point,
        }
        base, is_head = checker.resolve_base(self.repo, env)
        self.assertEqual((fork_point, False), (base, is_head))
        rc, err = _run_check(self.repo, env)
        self.assertEqual(0, rc, err)

    def test_ci_event_base_deletion_fails(self) -> None:
        """Fail under CI when a pull request deletes a specification record.

        The default branch is named ``trunk``, so no default-branch
        candidate resolves. The event base is the only resolvable
        input, and the deletion cannot hide behind a fallback.
        """
        _git(self.repo, "branch", "-m", "trunk")
        fork_point = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "feature")
        _git(self.repo, "rm", "-q", "spec/requirements/REQ-CLI-00001.yaml")
        _git(self.repo, "commit", "-q", "-m", "delete record")
        env = {
            "CI": "true",
            "GITHUB_EVENT_NAME": "pull_request",
            "PULL_REQUEST_BASE_SHA": fork_point,
        }
        rc, err = _run_check(self.repo, env)
        self.assertEqual(1, rc)
        self.assertIn("requirement.deleted", err)
        self.assertIn("REQ-CLI-00001", err)

    def test_ci_merge_commit_base_branch_advanced_text_immutability(self) -> None:
        """Fail on an unapproved text edit through the selector binding.

        The base branch advances with an implementation-only change
        after the pull request forks, and CI checks out a synthetic
        merge commit whose first parent is the base branch tip. The
        selector maps ``PULL_REQUEST_BASE_SHA`` and that merge commit
        to ``HEAD^1``; feeding the selected value to the check as
        ``GITHUB_BASE_SHA`` (the workflow binding) must fail on the
        pull request's unapproved requirement text edit, even though
        the edit is otherwise invisible against the fork point.
        """
        fork_point = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self.req.write_text(_REWORDED)
        _git(self.repo, "commit", "-q", "-am", "reword")
        _git(self.repo, "checkout", "-q", "main")
        (self.repo / "src-main.go").write_text("package main\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "implementation change on main")
        _git(self.repo, "merge", "-q", "--no-edit", "feature")
        first_parent = _git(self.repo, "rev-parse", "HEAD^1")
        selection = selector.select(
            {
                "GITHUB_EVENT_NAME": "pull_request",
                "PULL_REQUEST_BASE_SHA": fork_point,
                "DEFAULT_BRANCH": "main",
            },
            self.repo,
        )
        self.assertEqual(selector.Selection(merge_base=first_parent), selection)
        env = {
            "CI": "true",
            "GITHUB_EVENT_NAME": "pull_request",
            "PULL_REQUEST_BASE_SHA": fork_point,
            "GITHUB_BASE_SHA": selection.merge_base,
        }
        rc, err = _run_check(self.repo, env)
        self.assertEqual(1, rc, err)
        self.assertIn("requirement.text_immutable", err)

    def test_self_comparison_flag_only_when_base_is_head(self) -> None:
        """Pass ``--allow-self-comparison`` only when the base equals HEAD."""
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with (
            patch.object(checker, "build_validator", return_value=(True, "")),
            patch.object(checker.subprocess, "run", side_effect=fake_run),
        ):
            with patch.object(checker, "resolve_base", return_value=("abc", False)):
                _run_check(self.repo)
            with patch.object(checker, "resolve_base", return_value=("abc", True)):
                _run_check(self.repo)
        self.assertNotIn("--allow-self-comparison", calls[0])
        self.assertIn("--allow-self-comparison", calls[1])
        self.assertIn("--base=abc", calls[0])

    def test_failure_message_includes_status(self) -> None:
        """Include the validator exit status in the failure message."""
        self.req.write_text(_NO_SHALL)
        _, err = _run_check(self.repo)
        self.assertIn("status 1", err)

    def test_staged_deletion_with_file_on_disk_is_not_detected(self) -> None:
        """Document that the working tree, not the index, is validated."""
        _git(self.repo, "rm", "-q", "--cached", "spec/requirements/REQ-CLI-00001.yaml")
        rc, err = _run_check(self.repo)
        self.assertEqual(0, rc, err)

    def test_untracked_invalid_draft_fails(self) -> None:
        """Document that an untracked invalid record fails the check."""
        draft = self.repo / "spec" / "requirements" / "REQ-CLI-00002.yaml"
        draft.write_text(_NO_SHALL.replace("00001", "00002"))
        rc, err = _run_check(self.repo)
        self.assertEqual(1, rc)
        self.assertIn("REQ-CLI-00002.yaml", err)


@unittest.skipUnless(
    shutil.which("go") and shutil.which("git") and shutil.which("pre-commit"),
    "go, git and pre-commit required",
)
class PreCommitHookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ok, message = checker.build_validator(Path(tmp) / "validator", REAL_REPO)
        if not ok:
            raise unittest.SkipTest(f"validator cannot be built offline: {message}")

    def test_hook_blocks_invalid_staged_change(self) -> None:
        """Run the real hook through pre-commit against a scratch clone."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = _make_repo(Path(tmp))
            shutil.copytree(
                REAL_REPO / "scripts",
                repo / "scripts",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            (repo / ".pre-commit-config.yaml").write_text(
                "repos:\n  - repo: local\n    hooks:\n"
                "      - id: spec-validator\n        name: spec-validator\n"
                "        entry: python3 scripts/check_spec_validator.py\n        language: system\n"
                "        pass_filenames: false\n        always_run: true\n"
            )
            _git(repo, "add", "-A")
            _git(repo, "commit", "-q", "-m", "hook")
            req = repo / "spec" / "requirements" / "REQ-CLI-00001.yaml"
            req.write_text(_NO_SHALL)
            _git(repo, "add", "-A")
            # The scratch clone is a local pre-commit run. Strip the
            # ambient CI and base-selection variables: a test process
            # that runs inside the repository's CI inherits CI=true and
            # base variables that name commits absent from the scratch
            # clone, so the hook would fail closed before the validator
            # prints the diagnostic asserted below.
            env = ci.clean_env()
            result = subprocess.run(
                ["pre-commit", "run", "spec-validator", "--all-files"],
                cwd=repo,
                capture_output=True,
                text=True,
                check=False,
                env=env,
            )
            self.assertNotEqual(0, result.returncode, result.stdout)
            self.assertIn("ears.shall_count", result.stdout + result.stderr)


@unittest.skipUnless(shutil.which("git"), "git required")
class ResolveBaseTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = _make_scratch_repo(Path(tmp.name))
        self.head = _git(self.repo, "rev-parse", "HEAD")

    def test_default_branch_at_head_uses_self_comparison(self) -> None:
        """Allow self-comparison when the default branch is at HEAD."""
        _git(self.repo, "branch", "main")
        self.assertEqual((self.head, True), checker.resolve_base(self.repo, {}))

    def test_diverged_branch_uses_merge_base(self) -> None:
        """Use the merge base when the branch has diverged from the default branch."""
        _git(self.repo, "branch", "main")
        _git(self.repo, "checkout", "-q", "-b", "feature")
        (self.repo / "b.txt").write_text("b")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "two")
        self.assertEqual((self.head, False), checker.resolve_base(self.repo, {}))

    def test_upstream_main_preferred_over_main(self) -> None:
        """Prefer upstream/main over a local main branch."""
        _git(self.repo, "branch", "main")
        (self.repo / "b.txt").write_text("b")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "two")
        new_head = _git(self.repo, "rev-parse", "HEAD")
        _git(self.repo, "update-ref", "refs/remotes/upstream/main", new_head)
        self.assertEqual((new_head, True), checker.resolve_base(self.repo, {}))

    def test_override_wins(self) -> None:
        """Prefer the base override over any default branch."""
        _git(self.repo, "branch", "main")
        self.assertEqual(
            ("HEAD", True),
            checker.resolve_base(self.repo, {checker.BASE_ENV: "HEAD"}),
        )
        self.assertEqual(
            ("HEAD^{commit}", True),
            checker.resolve_base(self.repo, {checker.BASE_ENV: "HEAD^{commit}"}),
        )

    def test_override_revision_operators_resolve(self) -> None:
        """Resolve revision operators like HEAD^ to determine base_is_head."""
        (self.repo / "b.txt").write_text("b")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "two")
        self.assertEqual(
            ("HEAD^", False),
            checker.resolve_base(self.repo, {checker.BASE_ENV: "HEAD^"}),
        )
        self.assertEqual(
            ("HEAD^{commit}", True),
            checker.resolve_base(self.repo, {checker.BASE_ENV: "HEAD^{commit}"}),
        )

    def test_github_base_ref_is_honoured(self) -> None:
        """Use origin/$GITHUB_BASE_REF when set and resolvable."""
        _git(self.repo, "update-ref", "refs/remotes/origin/release", self.head)
        self.assertEqual(
            (self.head, True),
            checker.resolve_base(self.repo, {"GITHUB_BASE_REF": "release"}),
        )

    def test_github_base_sha_is_honoured(self) -> None:
        """Use GITHUB_BASE_SHA when it resolves."""
        self.assertEqual(
            (self.head, True),
            checker.resolve_base(self.repo, {"GITHUB_BASE_SHA": self.head}),
        )

    def test_unresolvable_override_is_passed_through(self) -> None:
        """Pass an unresolvable override through so the validator reports it."""
        self.assertEqual(
            ("no-such-ref", False),
            checker.resolve_base(self.repo, {checker.BASE_ENV: "no-such-ref"}),
        )

    def test_event_base_resolves_by_event_name_in_ci(self) -> None:
        """Use the event base that GITHUB_EVENT_NAME selects under CI.

        Each event base names the first commit, an ancestor of HEAD,
        so its merge base with HEAD is itself and the base is not HEAD.
        """
        (self.repo / "b.txt").write_text("b")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "two")
        expected = _git(self.repo, "merge-base", self.head, "HEAD")
        cases = {
            "pull_request": "PULL_REQUEST_BASE_SHA",
            "merge_group": "MERGE_GROUP_BASE_SHA",
            "push": "PUSH_BEFORE_SHA",
        }
        for event, env_var in cases.items():
            with self.subTest(event=event):
                env = {"CI": "true", "GITHUB_EVENT_NAME": event, env_var: self.head}
                self.assertEqual(
                    (expected, False), checker.resolve_base(self.repo, env)
                )

    def test_ci_ignores_github_base_ref_and_default_candidates(self) -> None:
        """Ignore GITHUB_BASE_REF and every default-branch ref under CI.

        ``main``, ``origin/main``, ``upstream/main``, and ``origin/HEAD``
        all resolve, so honoring ``GITHUB_BASE_REF`` or the default
        candidates would return a base instead of the HEAD fallback.
        """
        _git(self.repo, "branch", "main")
        _git(self.repo, "update-ref", "refs/remotes/origin/main", self.head)
        _git(self.repo, "update-ref", "refs/remotes/upstream/main", self.head)
        _git(self.repo, "update-ref", "refs/remotes/origin/HEAD", self.head)
        _git(self.repo, "checkout", "-q", "-b", "feature")
        (self.repo / "b.txt").write_text("b")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "two")
        env = {"CI": "true", "GITHUB_BASE_REF": "main"}
        self.assertEqual(("HEAD", True), checker.resolve_base(self.repo, env))

    def test_ci_unmapped_event_base_is_not_used(self) -> None:
        """Ignore an event base variable when GITHUB_EVENT_NAME maps to no event."""
        _git(self.repo, "branch", "main")
        (self.repo / "b.txt").write_text("b")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "two")
        env = {
            "CI": "true",
            "GITHUB_EVENT_NAME": "workflow_dispatch",
            "PUSH_BEFORE_SHA": self.head,
        }
        self.assertEqual(("HEAD", True), checker.resolve_base(self.repo, env))

    def test_ci_absent_event_base_sha_resolves_no_base(self) -> None:
        """Resolve no base when the event base SHA is absent from the checkout."""
        _git(self.repo, "branch", "main")
        (self.repo / "b.txt").write_text("b")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "two")
        env = {
            "CI": "true",
            "GITHUB_EVENT_NAME": "pull_request",
            "PULL_REQUEST_BASE_SHA": "0" * 40,
        }
        self.assertEqual(("HEAD", True), checker.resolve_base(self.repo, env))

    def test_event_base_ignored_outside_ci(self) -> None:
        """Ignore the event base outside CI and use the default branch.

        ``PUSH_BEFORE_SHA`` names HEAD while ``main`` names the first
        commit, so the two tiers resolve differently. The assertion
        pins the outside-CI order: the event variables are not
        forwarded, and only the default candidates resolve.
        """
        _git(self.repo, "branch", "main")
        (self.repo / "b.txt").write_text("b")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "two")
        new_head = _git(self.repo, "rev-parse", "HEAD")
        env = {
            "GITHUB_EVENT_NAME": "push",
            "PUSH_BEFORE_SHA": new_head,
        }
        self.assertEqual((self.head, False), checker.resolve_base(self.repo, env))


class CheckFailClosedUnitTests(unittest.TestCase):
    """Go-free coverage for ``check()``'s CI fail-closed branch.

    ``CheckEndToEndTests.test_ci_missing_base_fails_closed`` rehearses the
    same behavior against the real Go-built validator, but that class is
    skipped entirely when ``go`` is absent, leaving the fail-closed
    branch untested in Go-free environments (see
    https://github.com/redhat-et/ProtoBot/pull/617#pullrequestreview-3522227181).
    The fail-closed check runs before ``build_validator`` is ever called,
    so patching ``resolve_base`` exercises it without a Go toolchain.
    """

    def test_ci_missing_base_fails_closed_without_go(self) -> None:
        """Fail closed, naming the missing inputs, when CI has no base."""
        env = {"CI": "true"}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(checker, "resolve_base", return_value=("HEAD", True)),
        ):
            repo = Path(tmp)
            rc, err = _run_check(repo, env)
        self.assertEqual(1, rc)
        _assert_ci_missing_base_message(self, err, repo, env)

    def test_ci_base_resolved_to_head_sha_fails_closed(self) -> None:
        """Fail closed when CI resolves a base SHA equal to HEAD."""
        env = {"CI": "true"}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(checker, "resolve_base", return_value=("a" * 40, True)),
        ):
            repo = Path(tmp)
            rc, err = _run_check(repo, env)
        self.assertEqual(1, rc)
        self.assertIn("equals HEAD", err)
        self.assertNotIn("no comparison base resolved in CI", err)

    def test_non_ci_missing_base_emits_fallback_note(self) -> None:
        """Fall back to comparing with HEAD and only note it outside CI."""
        completed = subprocess.CompletedProcess([], 0, stdout="", stderr="")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(checker, "resolve_base", return_value=("HEAD", True)),
            patch.object(checker, "build_validator", return_value=(True, "")),
            patch.object(checker.subprocess, "run", return_value=completed),
        ):
            rc, err = _run_check(Path(tmp), {})
        self.assertEqual(0, rc, err)
        self.assertIn(checker.FALLBACK_NOTE, err)


@unittest.skipUnless(shutil.which("git"), "git required")
class CheckCiBaseUnitTests(unittest.TestCase):
    """Go-free ``check()`` coverage for CI base resolution.

    These tests drive the real ``resolve_base`` on a scratch repo, so
    they need git. They need no Go: the fail-closed branch runs before
    ``build_validator``, and the passing scenario swaps the build for a
    stub validator script that records its arguments and exits 0.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = _make_scratch_repo(Path(self.tmp.name))
        self.head = _git(self.repo, "rev-parse", "HEAD")

    def _run_check_with_validator_stubbed(
        self, env: dict[str, str]
    ) -> tuple[int, str, list[str]]:
        """Run ``check`` with a stub validator that records its arguments.

        The stub replaces ``build_validator`` with a function that
        writes a no-op script. The script writes its arguments to a
        file and exits 0. Git queries must run for real so
        ``resolve_base`` resolves against the scratch repo. Patching
        ``subprocess.run`` outright would silence those queries too.
        """
        record = Path(self.tmp.name) / "validator-args"
        # Quote the destination: a TMPDIR whose name contains a space
        # would otherwise break the shell redirection.
        script = (
            f'#!/bin/sh\nprintf "%s\\n" "$@" > {shlex.quote(str(record))}\nexit 0\n'
        )

        def stub_build(output: Path, repo_root: Path) -> tuple[bool, str]:
            output.write_text(script)
            output.chmod(0o755)
            return True, ""

        with patch.object(checker, "build_validator", side_effect=stub_build):
            rc, err = _run_check(self.repo, env)
        args = record.read_text().splitlines() if record.exists() else []
        return rc, err, args

    def test_ci_missing_base_ignores_resolvable_base_ref(self) -> None:
        """Fail closed under CI even when GITHUB_BASE_REF and main resolve."""
        _git(self.repo, "branch", "main")
        env = {"CI": "true", "GITHUB_BASE_REF": "main"}
        rc, err, _ = self._run_check_with_validator_stubbed(env)
        self.assertEqual(1, rc)
        _assert_ci_missing_base_message(self, err, self.repo, env)

    def test_ci_absent_event_base_sha_fails_closed(self) -> None:
        """Fail closed under CI when the event base SHA is absent.

        ``main`` also resolves, so leaked default-branch candidates
        would reach the stub validator and return 0 instead.
        """
        _git(self.repo, "branch", "main")
        env = {
            "CI": "true",
            "GITHUB_EVENT_NAME": "pull_request",
            "PULL_REQUEST_BASE_SHA": "0" * 40,
        }
        rc, err, _ = self._run_check_with_validator_stubbed(env)
        self.assertEqual(1, rc)
        _assert_ci_missing_base_message(self, err, self.repo, env)

    def test_ci_ignored_event_base_reported_as_ignored(self) -> None:
        """Report an ignored event base as ignored, never as unresolved.

        ``GITHUB_EVENT_NAME`` is ``push``, so the run selects
        ``PUSH_BEFORE_SHA``, which is not set. ``PULL_REQUEST_BASE_SHA``
        names a commit that exists, but a push event ignores it.
        """
        env = {
            "CI": "true",
            "GITHUB_EVENT_NAME": "push",
            "PULL_REQUEST_BASE_SHA": self.head,
        }
        rc, err, _ = self._run_check_with_validator_stubbed(env)
        self.assertEqual(1, rc)
        _assert_ci_missing_base_message(self, err, self.repo, env)
        self.assertIn("PUSH_BEFORE_SHA is not set", err)
        self.assertIn("PULL_REQUEST_BASE_SHA is set but ignored for a push event", err)
        self.assertNotIn("PULL_REQUEST_BASE_SHA is set but resolves to no commit", err)

    def test_ci_resolvable_event_base_runs_validator(self) -> None:
        """Run the validator under CI against the event base, not HEAD.

        ``MERGE_GROUP_BASE_SHA`` names the first commit while HEAD is
        the second, so the run compares the two and must not
        self-compare.
        """
        (self.repo / "b.txt").write_text("b")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "two")
        env = {
            "CI": "true",
            "GITHUB_EVENT_NAME": "merge_group",
            "MERGE_GROUP_BASE_SHA": self.head,
        }
        rc, err, args = self._run_check_with_validator_stubbed(env)
        self.assertEqual(0, rc, err)
        self.assertIn(f"--base={self.head}", args)
        self.assertNotIn("--allow-self-comparison", args)


class BuildValidatorTests(unittest.TestCase):
    def _completed(self, rc: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], rc, stdout="", stderr=stderr)

    def test_build_is_offline(self) -> None:
        """Build with module downloads, workspaces and network lookups disabled."""
        with patch.object(
            checker.subprocess, "run", return_value=self._completed(0)
        ) as run:
            ok, message = checker.build_validator(Path("/tmp/out"), REAL_REPO)
        self.assertTrue(ok)
        self.assertEqual("", message)
        env = run.call_args.kwargs["env"]
        self.assertEqual("off", env["GOPROXY"])
        self.assertEqual("off", env["GOWORK"])

    def test_build_uses_vendor_when_vendor_present(self) -> None:
        """Build with -mod=vendor when validator/vendor/ is present."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "validator" / "vendor").mkdir(parents=True)
            with patch.object(
                checker.subprocess, "run", return_value=self._completed(0)
            ) as run:
                ok, message = checker.build_validator(Path("/tmp/out"), repo)
            self.assertTrue(ok)
            self.assertEqual("", message)
            env = run.call_args.kwargs["env"]
            self.assertEqual("off", env["GOPROXY"])
            self.assertEqual("off", env["GOWORK"])
            self.assertEqual("-mod=vendor", env["GOFLAGS"])

    def test_build_uses_readonly_when_vendor_absent(self) -> None:
        """Build with -mod=readonly when validator/vendor/ is absent."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            (repo / "validator").mkdir()
            with patch.object(
                checker.subprocess, "run", return_value=self._completed(0)
            ) as run:
                ok, message = checker.build_validator(Path("/tmp/out"), repo)
            self.assertTrue(ok)
            self.assertEqual("", message)
            env = run.call_args.kwargs["env"]
            self.assertEqual("off", env["GOPROXY"])
            self.assertEqual("off", env["GOWORK"])
            self.assertEqual("-mod=readonly", env["GOFLAGS"])

    def test_dependency_failure_is_reported_as_offline_problem(self) -> None:
        """Report unresolved module dependencies as an offline problem."""
        failure = self._completed(1, "go: module lookup disabled by GOPROXY=off")
        with patch.object(checker.subprocess, "run", return_value=failure):
            ok, message = checker.build_validator(Path("/tmp/out"), REAL_REPO)
        self.assertFalse(ok)
        self.assertIn("could not be resolved offline", message)

    def test_compile_failure_is_reported_verbatim(self) -> None:
        """Report a compile failure without the offline explanation."""
        failure = self._completed(1, "main.go:3: syntax error")
        with patch.object(checker.subprocess, "run", return_value=failure):
            ok, message = checker.build_validator(Path("/tmp/out"), REAL_REPO)
        self.assertFalse(ok)
        self.assertIn("syntax error", message)
        self.assertNotIn("offline", message)

    def test_missing_go_fails_with_message(self) -> None:
        """Fail with a clear message when go is not on PATH."""
        with patch.object(checker.subprocess, "run", side_effect=FileNotFoundError):
            ok, message = checker.build_validator(Path("/tmp/out"), REAL_REPO)
        self.assertFalse(ok)
        self.assertIn("go not found", message)

    def test_check_returns_failure_when_build_fails(self) -> None:
        """Return failure and print the message when the build fails."""
        with (
            patch.object(checker, "resolve_base", return_value=("HEAD", True)),
            patch.object(checker, "build_validator", return_value=(False, "boom")),
        ):
            rc, err = _run_check(REAL_REPO)
        self.assertEqual(1, rc)
        self.assertIn("boom", err)


class MainTests(unittest.TestCase):
    def test_main_returns_check_result(self) -> None:
        """Return the exit code produced by check."""
        with patch.object(checker, "check", return_value=1) as check:
            self.assertEqual(1, checker.main([]))
        check.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
