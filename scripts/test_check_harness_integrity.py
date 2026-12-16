from __future__ import annotations

import contextlib
import hashlib
import io
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

if __package__:
    from scripts import check_harness_integrity as checker
    from scripts import host_tool
else:
    import check_harness_integrity as checker
    import host_tool

# Minimal valid frontmatter for stub local-file-reference fixtures (issue
# #721): check_harness_local_file_references requires the referenced agent
# file to exist, and main()'s check_agent_files validates every discovered
# .fullsend/agents/*.md file's frontmatter regardless of which harness
# references it, so a stub backing file must satisfy both.
_STUB_AGENT_FRONTMATTER = (
    "---\nname: stub\ndescription: Stub agent for local-file-reference tests.\n"
    "tools: Read, Write\n---\nstub body\n"
)

# A minimal host_files block declaring all three ADR-0006 Scoped WIF
# credential-transport entries (issue #964), for standalone coordinator
# harness fixtures that expect a clean check_harness_file() pass. Callers
# that use this must also stage ".fullsend/env/gcp-vertex.env" on disk
# (check_standalone_host_files requires the non-optional, non-expanded
# entry to exist).
_STUB_COORDINATOR_WIF_HOST_FILES = (
    "host_files:\n"
    "  - src: env/gcp-vertex.env\n"
    "    dest: /sandbox/workspace/.env.d/gcp-vertex.env\n"
    "    expand: true\n"
    "  - src: ${GOOGLE_APPLICATION_CREDENTIALS}\n"
    "    dest: /tmp/.gcp-credentials.json\n"
    "    optional: true\n"
    "  - src: ${GCP_OIDC_TOKEN_FILE}\n"
    "    dest: /sandbox/workspace/.gcp-oidc-token\n"
    "    optional: true\n"
)


class _TestResponse(io.BytesIO):
    """A byte response with a configurable final URL for isolated tests."""

    def __init__(self, content: bytes, final_url: object) -> None:
        """Initialize response bytes and the final URL reported to callers."""
        super().__init__(content)
        self.final_url = final_url

    def geturl(self) -> object:
        """Return the test response's configured final URL value."""
        return self.final_url


def _write_empty_lock(repo_root: Path, *paths: Path) -> None:
    """Write fresh lock entries with no dependencies for test harnesses."""
    lock_path = repo_root / ".fullsend" / "lock.yaml"
    lock_data = {
        "version": 1,
        "harnesses": {
            path.stem: {
                "source": f"harness/{path.name}",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "dependencies": [],
            }
            for path in paths
        },
    }
    lock_path.write_text(checker.yaml.safe_dump(lock_data), encoding="utf-8")


class HarnessIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        """Create an isolated harness directory for each test.

        Also stages the local files that this class's fixtures commonly
        name in ``agent:``/``pre_script:``/``post_script:`` fields
        (``agents/protobot-coordinator.md`` and ``scripts/pre.sh`` /
        ``scripts/post.sh``), so existing fixtures that expect a clean pass
        resolve those references against a real file, matching
        ``check_harness_local_file_references`` (issue #721). Fixtures that
        intentionally test a missing reference use a distinct filename
        (e.g. ``agents/nonexistent.md``) and are unaffected.
        """
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.harness_dir = self.root / ".fullsend" / "harness"
        self.harness_dir.mkdir(parents=True)
        self.path = self.harness_dir / "code.yaml"
        agent_dir = self.root / ".fullsend" / "agents"
        agent_dir.mkdir(parents=True)
        (agent_dir / "protobot-coordinator.md").write_text(
            _STUB_AGENT_FRONTMATTER, encoding="utf-8"
        )
        scripts_dir = self.root / ".fullsend" / "scripts"
        scripts_dir.mkdir(parents=True)
        (scripts_dir / "pre.sh").write_text("", encoding="utf-8")
        (scripts_dir / "post.sh").write_text("", encoding="utf-8")

    def write_harness(self, content: str, filename: str = "code.yaml") -> Path:
        """Write one harness entry and return its path."""
        target_path = self.harness_dir / filename
        target_path.write_text(content, encoding="utf-8")
        return target_path

    def write_local_file(self, relative_path: str) -> Path:
        """Create one file relative to .fullsend/ and return its path."""
        target_path = self.harness_dir.parent / relative_path
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text("", encoding="utf-8")
        return target_path

    def test_valid_base_entry_is_accepted_offline(self) -> None:
        """Accept a pinned base without making a network request."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'---\nbase: "{base}" \t\n\ntimeout_minutes: 5\n')

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            self.assertEqual([], checker.check_harness_file(path))

        build_opener.assert_not_called()

    def test_prerelease_and_build_pin_is_accepted_by_parser(self) -> None:
        """Accept prerelease and build metadata in a pinned base URL."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/"
            "v1.2.3-rc.1+build.2/harness/code.yaml#sha256=" + "a" * 64
        )

        pinned = checker.parse_pinned_base(base)

        self.assertEqual(base.rsplit("#", maxsplit=1)[0], pinned.fetch_url)
        self.assertEqual("a" * 64, pinned.expected_sha256)

    def test_harness_read_failure_reports_exception_type_only(self) -> None:
        """Distinguish local read failures without exposing their details."""
        errors = (
            FileNotFoundError("private missing path"),
            PermissionError("private permission detail"),
            UnicodeDecodeError("utf-8", b"\xff", 0, 1, "private decode detail"),
        )

        for error in errors:
            with self.subTest(error_type=type(error).__name__):
                with patch.object(Path, "read_text", side_effect=error):
                    diagnostic = checker.check_harness_file(self.path)[0]

                self.assertTrue(
                    diagnostic.endswith(
                        f"cannot read harness YAML ({type(error).__name__})"
                    )
                )
                self.assertNotIn(str(error), diagnostic)

    def test_invalid_url_and_unsafe_path_are_rejected(self) -> None:
        """Reject non-pinned URLs and unsafe repository paths."""
        invalid_urls = (
            "http://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64,
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/../code.yaml#sha256=" + "a" * 64,
            "https://example.com/fullsend-ai/agents/v1.2.3/code.yaml#sha256="
            + "a" * 64,
            (
                "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
                "harness/code.yaml#sha256=bad-hash"
            ),
        )
        for url in invalid_urls:
            with self.subTest(url=url):
                path = self.write_harness(f'base: "{url}"\n')
                diagnostic = checker.check_harness_file(path)[0]
                self.assertIn("code.yaml", diagnostic)
                self.assertIn("base", diagnostic)

    def test_noncanonical_base_key_and_value_quoting_are_rejected(self) -> None:
        """Reject base entries that do not use canonical YAML quoting."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        entries = (
            f"base: {base}\n",
            f"base: '{base}'\n",
            f'"base": "{base}"\n',
            f"'base': \"{base}\"\n",
        )
        for entry in entries:
            with self.subTest(entry=entry):
                path = self.write_harness(entry)
                self.assertTrue(checker.check_harness_file(path))

    def test_trailing_comment_after_base_scalar_is_rejected(self) -> None:
        """Reject comments after the quoted base scalar."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'base: "{base}" # pinned upstream file\n')

        diagnostic = checker.check_harness_file(path)[0]

        self.assertIn("base value must be one YAML scalar", diagnostic)

    def test_uppercase_sha256_is_rejected(self) -> None:
        """Reject uppercase characters in the SHA-256 fragment."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "A" * 64
        )
        path = self.write_harness(f'base: "{base}"\n')

        diagnostic = checker.check_harness_file(path)[0]

        self.assertIn("base must be", diagnostic)

    def test_missing_base_is_rejected(self) -> None:
        """Reject a non-standalone harness missing a top-level base entry."""
        path = self.write_harness(
            "# base: this comment does not count\n"
            "env:\n"
            "  default:\n"
            "    base: this nested value does not count\n"
        )

        diagnostic = checker.check_harness_file(path)[0]

        self.assertIn("code.yaml", diagnostic)
        self.assertIn("missing top-level base entry", diagnostic)

    def test_missing_base_is_accepted_as_standalone_harness(self) -> None:
        """Accept an approved standalone harness missing a top-level base entry."""
        path = self.write_harness(
            "# base: this comment does not count\n"
            "env:\n"
            "  default:\n"
            "    base: this nested value does not count\n"
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n" + _STUB_COORDINATOR_WIF_HOST_FILES,
            filename="protobot-coordinator.yaml",
        )
        self.write_local_file("env/gcp-vertex.env")

        self.assertIsNone(checker.load_pinned_base(path, harness_root=self.harness_dir))
        self.assertEqual(
            [], checker.check_harness_file(path, harness_root=self.harness_dir)
        )

    def test_standalone_harness_with_explicit_base_key_is_rejected(self) -> None:
        """Reject an explicit ``? base`` key that hides a composed base."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(
            "? base\n"
            f': "{base}"\n'
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            filename="protobot-coordinator.yaml",
        )

        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.load_pinned_base(path, harness_root=self.harness_dir)
        self.assertIn("supported", str(error.exception))

        diagnostics = checker.check_harness_file(path, harness_root=self.harness_dir)
        self.assertTrue(
            any("supported" in diagnostic for diagnostic in diagnostics),
            f"Expected hidden base diagnostic, got: {diagnostics}",
        )

    def test_standalone_harness_with_flow_style_base_is_rejected(self) -> None:
        """Reject a flow-style mapping that hides a composed base."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(
            f'{{base: "{base}", role: retro}}\n',
            filename="protobot-coordinator.yaml",
        )

        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.load_pinned_base(path, harness_root=self.harness_dir)
        self.assertIn("supported", str(error.exception))

    def test_standalone_harness_with_merged_base_is_rejected(self) -> None:
        """Reject a base inherited through a YAML merge key."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(
            "defaults: &defaults\n"
            f'  base: "{base}"\n'
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n"
            "<<: *defaults\n",
            filename="protobot-coordinator.yaml",
        )

        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.load_pinned_base(path, harness_root=self.harness_dir)
        self.assertIn("supported", str(error.exception))

    def test_standalone_exemption_requires_pyyaml(self) -> None:
        """Refuse to grant the standalone exemption when PyYAML is unavailable."""
        path = self.write_harness(
            "role: retro\n",
            filename="protobot-coordinator.yaml",
        )

        with (
            patch.object(checker, "yaml", None),
            self.assertRaises(checker.HarnessIntegrityError) as error,
        ):
            checker.load_pinned_base(path, harness_root=self.harness_dir)
        self.assertIn("PyYAML is required", str(error.exception))

    def test_hidden_base_review_role_check_fails_closed(self) -> None:
        """Use the hidden-base parse result when detecting review harnesses."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/review.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'? base\n: "{base}"\n')

        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker._is_review_harness(path, harness_root=self.harness_dir)
        self.assertIn("cannot determine harness role", str(error.exception))

    def test_missing_base_is_accepted_without_network_request_online(self) -> None:
        """Skip the pin fetch entirely for a base-less standalone harness, even online."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n" + _STUB_COORDINATOR_WIF_HOST_FILES,
            filename="protobot-coordinator.yaml",
        )
        self.write_local_file("env/gcp-vertex.env")

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            self.assertEqual(
                [],
                checker.check_harness_file(
                    path, online=True, harness_root=self.harness_dir
                ),
            )

        build_opener.assert_not_called()

    def test_leading_dots_in_standalone_harness_name_is_rejected(self) -> None:
        """Reject a file named ..protobot-coordinator.yaml missing a top-level base entry."""
        path = self.write_harness(
            "role: retro\nagent: agents/protobot-coordinator.md\n",
            filename="..protobot-coordinator.yaml",
        )
        self.assertFalse(
            checker._is_standalone_harness(path, harness_root=self.harness_dir)
        )
        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.load_pinned_base(path, harness_root=self.harness_dir)
        self.assertIn("missing top-level base entry", str(error.exception))

    def test_is_standalone_harness_with_and_without_top_level_base(self) -> None:
        """A base-backed coordinator is name-approved but not truly standalone."""
        standalone_path = self.write_harness(
            "role: coordinator\n",
            filename="protobot-coordinator.yaml",
        )
        self.assertTrue(
            checker._is_approved_standalone_basename(
                standalone_path, harness_root=self.harness_dir
            )
        )
        self.assertTrue(
            checker._is_standalone_harness(
                standalone_path, harness_root=self.harness_dir
            )
        )

        base_backed_path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.0.0/harness/retro.yaml#sha256={"a" * 64}"\n'
            "role: coordinator\n",
            filename="protobot-coordinator.yaml",
        )
        self.assertTrue(
            checker._is_approved_standalone_basename(
                base_backed_path, harness_root=self.harness_dir
            )
        )
        self.assertFalse(
            checker._is_standalone_harness(
                base_backed_path, harness_root=self.harness_dir
            )
        )

    def test_harness_base_tags_includes_base_backed_coordinator(self) -> None:
        """A base-backed protobot-coordinator.yaml's tag is discovered, not skipped."""
        self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.2.3/harness/retro.yaml#sha256={"a" * 64}"\n',
            filename="protobot-coordinator.yaml",
        )
        tags = checker._harness_base_tags(self.root)
        self.assertIn("v1.2.3", tags)

    def test_standalone_harness_missing_privilege_levels_is_rejected(self) -> None:
        """Reject an approved standalone harness missing privilege_levels."""
        path = self.write_harness(
            "role: retro\nagent: agents/protobot-coordinator.md\n",
            filename="protobot-coordinator.yaml",
        )
        diagnostics = checker.check_harness_file(path, harness_root=self.harness_dir)
        self.assertTrue(
            any("missing required privilege_levels" in d for d in diagnostics),
            f"Expected missing privilege_levels diagnostic, got: {diagnostics}",
        )
        standalone_diagnostics = checker.check_coordinator_privilege_levels(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any(
                "missing required privilege_levels" in d for d in standalone_diagnostics
            ),
            f"Expected missing privilege_levels diagnostic, got: {standalone_diagnostics}",
        )

    def test_standalone_harness_wrong_privilege_level_is_rejected(self) -> None:
        """Reject an approved standalone harness with invalid privilege_levels."""
        for bad_levels in (
            "privilege_levels:\n  pre_script: write\n  runtime: read\n  post_script: write\n",
            "privilege_levels:\n  pre_script: read\n  runtime: write\n  post_script: write\n",
            "privilege_levels:\n  pre_script: read\n  runtime: read\n  post_script: read\n",
            "privilege_levels:\n  pre_script: read\n  runtime: read\n",
        ):
            with self.subTest(bad_levels=bad_levels):
                path = self.write_harness(
                    f"role: retro\nagent: agents/protobot-coordinator.md\n{bad_levels}",
                    filename="protobot-coordinator.yaml",
                )
                diagnostics = checker.check_harness_file(
                    path, harness_root=self.harness_dir
                )
                self.assertTrue(
                    any("invalid privilege_levels" in d for d in diagnostics),
                    f"Expected invalid privilege_levels diagnostic for {bad_levels}, got: {diagnostics}",
                )

    def test_standalone_harness_flow_style_privilege_levels_is_accepted(self) -> None:
        """Accept an approved standalone harness with flow-style privilege_levels."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels: {pre_script: read, runtime: read, post_script: write}\n"
            + _STUB_COORDINATOR_WIF_HOST_FILES,
            filename="protobot-coordinator.yaml",
        )
        self.write_local_file("env/gcp-vertex.env")
        self.assertEqual(
            [],
            checker.check_coordinator_privilege_levels(
                path, harness_root=self.harness_dir
            ),
        )
        self.assertEqual(
            [], checker.check_harness_file(path, harness_root=self.harness_dir)
        )

    def test_check_harness_files_passes_harness_root(self) -> None:
        """Forward harness_root to individual file checks in check_harness_files."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n" + _STUB_COORDINATOR_WIF_HOST_FILES,
            filename="protobot-coordinator.yaml",
        )
        self.write_local_file("env/gcp-vertex.env")
        self.assertEqual(
            [],
            checker.check_harness_files([path], harness_root=self.harness_dir),
        )

    def test_standalone_harness_with_duplicate_privilege_levels_is_rejected(
        self,
    ) -> None:
        """Reject an approved standalone harness declaring duplicate privilege_levels."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            filename="protobot-coordinator.yaml",
        )
        diagnostics = checker.check_harness_file(path, harness_root=self.harness_dir)
        self.assertTrue(
            any(
                "duplicate top-level privilege_levels entries" in d for d in diagnostics
            ),
            f"Expected duplicate privilege_levels diagnostic, got: {diagnostics}",
        )
        standalone_diagnostics = checker.check_coordinator_privilege_levels(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any(
                "duplicate top-level privilege_levels entries" in d
                for d in standalone_diagnostics
            ),
            f"Expected duplicate privilege_levels diagnostic, got: {standalone_diagnostics}",
        )

    def test_standalone_harness_nested_privilege_levels_is_ignored(self) -> None:
        """Reject a standalone harness with nested privilege_levels and no top-level key."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "env:\n"
            "  default:\n"
            "    privilege_levels:\n"
            "      pre_script: read\n"
            "      runtime: read\n"
            "      post_script: write\n",
            filename="protobot-coordinator.yaml",
        )
        diagnostics = checker.check_harness_file(path, harness_root=self.harness_dir)
        self.assertTrue(
            any("missing required privilege_levels" in d for d in diagnostics),
            f"Expected missing required privilege_levels diagnostic, got: {diagnostics}",
        )
        standalone_diagnostics = checker.check_coordinator_privilege_levels(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any(
                "missing required privilege_levels" in d for d in standalone_diagnostics
            ),
            f"Expected missing required privilege_levels diagnostic, got: {standalone_diagnostics}",
        )

    def test_non_standalone_harness_does_not_require_privilege_levels(self) -> None:
        """Do not require privilege_levels on regular harnesses."""
        path = self.write_harness(
            "base: https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/harness/code.yaml#sha256="
            + "a" * 64
            + "\n",
            filename="code.yaml",
        )
        self.assertEqual(
            [],
            checker.check_coordinator_privilege_levels(
                path, harness_root=self.harness_dir
            ),
        )

    def test_base_backed_coordinator_missing_privilege_levels_is_rejected(
        self,
    ) -> None:
        """Reject a base-backed protobot-coordinator.yaml missing local privilege_levels."""
        path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.0.0/harness/retro.yaml#sha256={"a" * 64}"\n'
            "role: coordinator\n",
            filename="protobot-coordinator.yaml",
        )
        expected_msg = (
            "declares base: but no local privilege_levels; base-inherited "
            "privilege levels are not resolved by this offline check, so "
            "coordinator privilege levels cannot be determined"
        )
        coordinator_diagnostics = checker.check_coordinator_privilege_levels(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any(expected_msg in d for d in coordinator_diagnostics),
            f"Expected offline base diagnostic, got: {coordinator_diagnostics}",
        )
        diagnostics = checker.check_harness_file(path, harness_root=self.harness_dir)
        self.assertTrue(
            any(expected_msg in d for d in diagnostics),
            f"Expected offline base diagnostic in check_harness_file, got: {diagnostics}",
        )

    def test_base_backed_coordinator_with_required_privilege_levels_is_accepted(
        self,
    ) -> None:
        """Accept a base-backed protobot-coordinator.yaml with required privilege_levels."""
        path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.0.0/harness/retro.yaml#sha256={"a" * 64}"\n'
            "role: coordinator\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            filename="protobot-coordinator.yaml",
        )
        self.assertEqual(
            [],
            checker.check_coordinator_privilege_levels(
                path, harness_root=self.harness_dir
            ),
        )

    def test_base_backed_coordinator_wrong_privilege_level_is_rejected(self) -> None:
        """Reject a base-backed protobot-coordinator.yaml with invalid privilege_levels."""
        path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.0.0/harness/retro.yaml#sha256={"a" * 64}"\n'
            "role: coordinator\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: write\n"
            "  post_script: write\n",
            filename="protobot-coordinator.yaml",
        )
        diagnostics = checker.check_coordinator_privilege_levels(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any("invalid privilege_levels" in d for d in diagnostics),
            f"Expected invalid privilege_levels diagnostic, got: {diagnostics}",
        )

    def test_missing_base_in_nested_subdirectory_is_rejected(self) -> None:
        """Reject a missing-base protobot-coordinator.yaml in a nested subdirectory."""
        nested_dir = self.harness_dir / "subdir"
        nested_dir.mkdir(parents=True, exist_ok=True)
        path = nested_dir / "protobot-coordinator.yaml"
        path.write_text(
            "role: retro\nagent: agents/protobot-coordinator.md\n",
            encoding="utf-8",
        )

        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.load_pinned_base(path, harness_root=self.harness_dir)
        self.assertIn("missing top-level base entry", str(error.exception))

        diagnostic = checker.check_harness_file(path, harness_root=self.harness_dir)[0]
        self.assertIn("missing top-level base entry", diagnostic)

    def test_nested_fullsend_harness_standalone_path_is_rejected(self) -> None:
        """Reject a nested .fullsend/harness/.../protobot-coordinator.yaml."""
        nested_dir = self.harness_dir / "x" / ".fullsend" / "harness"
        nested_dir.mkdir(parents=True, exist_ok=True)
        path = nested_dir / "protobot-coordinator.yaml"
        path.write_text(
            "role: retro\nagent: agents/protobot-coordinator.md\n",
            encoding="utf-8",
        )
        self.assertFalse(
            checker._is_standalone_harness(path, harness_root=self.harness_dir)
        )
        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.load_pinned_base(path, harness_root=self.harness_dir)
        self.assertIn("missing top-level base entry", str(error.exception))

        diagnostic = checker.check_harness_file(path, harness_root=self.harness_dir)[0]
        self.assertIn("missing top-level base entry", diagnostic)

    def test_empty_base_entry_is_rejected(self) -> None:
        """Reject base entries with no value."""
        for entry in ("base:", 'base: ""', "base:   "):
            with self.subTest(entry=entry):
                path = self.write_harness(entry + "\n")
                with self.assertRaises(checker.HarnessIntegrityError) as error:
                    checker.load_pinned_base(path)
                self.assertIn("base entry has no value", str(error.exception))
                diagnostic = checker.check_harness_file(path)[0]
                self.assertIn("base entry has no value", diagnostic)

    @staticmethod
    def _parse_simple_yaml(content: str) -> dict[str, object]:
        """Parse simple top-level YAML keys, mappings, and lists without PyYAML."""
        data: dict[str, object] = {}
        current_map: dict[str, str] | None = None
        current_list: list[str] | None = None
        for line in content.splitlines():
            stripped = line.strip()
            if not stripped or stripped == "---" or stripped.startswith("#"):
                continue
            if stripped.startswith("- "):
                if current_list is not None:
                    current_list.append(stripped[2:].strip().strip("\"'"))
                continue
            current_list = None
            if line.startswith("  ") and current_map is not None:
                if ":" in stripped:
                    k, v = stripped.split(":", 1)
                    current_map[k.strip()] = v.strip().strip("\"'")
                continue
            current_map = None
            if ":" in stripped:
                k, v = stripped.split(":", 1)
                k = k.strip()
                v = v.strip().strip("\"'")
                if not v:
                    if k == "providers":
                        current_list = []
                        data[k] = current_list
                    elif k == "privilege_levels":
                        current_map = {}
                        data[k] = current_map
                else:
                    data[k] = v
        return data

    def test_real_protobot_coordinator_yaml(self) -> None:
        """Verify the checked-in protobot-coordinator.yaml contract."""
        import importlib

        try:
            yaml = importlib.import_module("yaml")
        except ImportError:
            yaml = None

        real_coordinator = (
            checker.REPO_ROOT / checker.HARNESS_DIRECTORY / "protobot-coordinator.yaml"
        )
        content = real_coordinator.read_text(encoding="utf-8")
        if yaml is not None:
            data = yaml.safe_load(content)
        else:
            data = self._parse_simple_yaml(content)

        self.assertEqual("retro", data.get("role"))
        self.assertEqual("agents/protobot-coordinator.md", data.get("agent"))
        self.assertEqual("scripts/pre-protobot-coordinator.sh", data.get("pre_script"))
        self.assertEqual(
            "scripts/post-protobot-coordinator.sh", data.get("post_script")
        )
        privilege_levels = data.get("privilege_levels", {})
        self.assertEqual("read", privilege_levels.get("pre_script"))
        self.assertEqual("read", privilege_levels.get("runtime"))
        self.assertEqual("write", privilege_levels.get("post_script"))
        self.assertEqual(
            {
                "pre_script": "read",
                "runtime": "read",
                "post_script": "write",
            },
            data.get("privilege_levels"),
        )
        expected_policy = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/"
            "policies/base.yaml#sha256="
            "3ed634401d87a1327fffe5e266272d930321484ce8a91dfa5fe447d4f2e00470"  # pragma: allowlist secret
        )
        self.assertEqual(expected_policy, data.get("policy"))
        image = data.get("image", "")
        self.assertEqual(
            "ghcr.io/fullsend-ai/fullsend-sandbox@sha256:bbad1fb38a2345a232bf49b6edb24ac63c4210780ea63ea89f820ba328e0dea4",  # pragma: allowlist secret
            image,
        )
        self.assertIn(
            "bbad1fb38a2345a232bf49b6edb24ac63c4210780ea63ea89f820ba328e0dea4",  # pragma: allowlist secret
            image,
        )
        self.assertEqual(["vertex-ai"], data.get("providers"))
        self.assertNotIn("base", data)
        self.assertNotIn("trigger", data)
        self.assertNotIn("overlays", data)
        self.assertEqual([], checker.check_harness_file(real_coordinator))

    def test_standalone_harness_with_duplicate_base_is_rejected(self) -> None:
        """Reject an approved standalone harness declaring duplicate base entries."""
        base1 = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        base2 = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/"
            "harness/code.yaml#sha256=" + "b" * 64
        )
        path = self.write_harness(
            f"base: {base1}\n"
            f"base: {base2}\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            filename="protobot-coordinator.yaml",
        )

        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.load_pinned_base(path, harness_root=self.harness_dir)
        self.assertIn("duplicate top-level base entries", str(error.exception))

        diagnostics = checker.check_harness_file(path, harness_root=self.harness_dir)
        self.assertTrue(
            any("duplicate top-level base entries" in d for d in diagnostics),
            f"Expected duplicate base diagnostic, got: {diagnostics}",
        )

    def test_standalone_harness_with_malformed_base_is_rejected(self) -> None:
        """Reject an approved standalone harness declaring a malformed base entry."""
        for bad_base in ('base: ""', "base:   ", "base: not-a-url"):
            with self.subTest(bad_base=bad_base):
                path = self.write_harness(
                    f"{bad_base}\n"
                    "privilege_levels:\n"
                    "  pre_script: read\n"
                    "  runtime: read\n"
                    "  post_script: write\n",
                    filename="protobot-coordinator.yaml",
                )
                with self.assertRaises(checker.HarnessIntegrityError):
                    checker.load_pinned_base(path, harness_root=self.harness_dir)

                diagnostics = checker.check_harness_file(
                    path, harness_root=self.harness_dir
                )
                self.assertTrue(
                    len(diagnostics) > 0,
                    f"Expected diagnostic for malformed base {bad_base}, got none",
                )

    def test_duplicate_base_entries_are_rejected(self) -> None:
        """Reject duplicate top-level base entries with line numbers."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'base: "{base}"\nbase: "{base}"\n')

        diagnostic = checker.check_harness_file(path)[0]

        self.assertIn("duplicate top-level base entries", diagnostic)
        self.assertIn("lines 1, 2", diagnostic)

    def test_malformed_base_scalar_is_rejected(self) -> None:
        """Reject trailing text after the base scalar."""
        path = self.write_harness('base: "not a URL" trailing text\n')

        diagnostic = checker.check_harness_file(path)[0]

        self.assertIn("code.yaml", diagnostic)
        self.assertIn("base value must be one YAML scalar", diagnostic)

    def test_online_hash_matches_exact_response_bytes(self) -> None:
        """Verify exact bytes from the pinned final response URL."""
        response_bytes = b"line one\r\n\x00line two"
        digest = hashlib.sha256(response_bytes).hexdigest()
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + digest
        )
        path = self.write_harness(f'base: "{base}"\n')
        fetch_url = base.rsplit("#", maxsplit=1)[0]

        with patch.object(
            checker.urllib.request,
            "build_opener",
        ) as build_opener:
            opener = build_opener.return_value
            opener.open.return_value = _TestResponse(response_bytes, fetch_url)
            diagnostics = checker.check_harness_file(path, online=True)

        self.assertEqual([], diagnostics)
        build_opener.assert_called_once()
        self.assertIsInstance(
            build_opener.call_args.args[0], checker._NoRedirectHandler
        )
        opener.open.assert_called_once_with(
            fetch_url,
            timeout=checker.NETWORK_TIMEOUT_SECONDS,
        )

    def test_online_hash_mismatch_fails(self) -> None:
        """Report when fetched bytes do not match the pinned digest."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "0" * 64
        )
        path = self.write_harness(f'base: "{base}"\n')
        fetch_url = base.rsplit("#", maxsplit=1)[0]

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = _TestResponse(
                b"different content",
                fetch_url,
            )
            diagnostic = checker.check_harness_file(path, online=True)[0]

        self.assertIn("code.yaml", diagnostic)
        self.assertIn("SHA-256 mismatch", diagnostic)

    def test_online_fetch_failure_fails(self) -> None:
        """Report fetch failures without exposing underlying URLs."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'base: "{base}"\n')
        raw_error = "network unavailable at https://example.com/private-target"

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.side_effect = URLError(raw_error)
            diagnostic = checker.check_harness_file(path, online=True)[0]

        self.assertIn("code.yaml", diagnostic)
        self.assertIn("failed to fetch", diagnostic)
        self.assertNotIn(raw_error, diagnostic)
        self.assertNotIn("https://example.com", diagnostic)

    def test_online_response_size_limit_fails(self) -> None:
        """Reject response bodies larger than the configured size limit."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'base: "{base}"\n')

        with (
            patch.object(checker, "MAX_RESPONSE_BYTES", 8),
            patch.object(checker, "RESPONSE_READ_CHUNK_BYTES", 4),
            patch.object(checker.urllib.request, "build_opener") as build_opener,
        ):
            build_opener.return_value.open.return_value = _TestResponse(
                b"x" * 9,
                base.rsplit("#", maxsplit=1)[0],
            )
            diagnostic = checker.check_harness_file(path, online=True)[0]

        self.assertIn("exceeds the 8-byte limit", diagnostic)

    def test_redirect_handler_rejects_before_following_target(self) -> None:
        """Reject redirects before urllib can issue a request to their target."""
        source_url = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml"
        )
        target_url = "https://example.com/private-redirect-target"
        handler = checker._NoRedirectHandler()
        parent = checker.urllib.request.OpenerDirector()
        handler.parent = parent
        request = checker.urllib.request.Request(source_url)

        with (
            patch.object(parent, "open") as target_request,
            self.assertRaises(checker._UnexpectedRedirectError) as error,
        ):
            handler.http_error_302(
                request,
                io.BytesIO(),
                302,
                "Found",
                {"location": target_url},
            )

        target_request.assert_not_called()
        self.assertNotIn(target_url, str(error.exception))
        self.assertEqual(
            "redirect rejected while fetching pinned base URL",
            str(error.exception),
        )

    def test_online_redirect_failure_uses_static_diagnostic(self) -> None:
        """Report redirect failures with their static sanitized message."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'base: "{base}"\n')

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.side_effect = (
                checker._UnexpectedRedirectError(
                    "redirect rejected while fetching pinned base URL"
                )
            )
            diagnostic = checker.check_harness_file(path, online=True)[0]

        self.assertIn("redirect rejected while fetching pinned base URL", diagnostic)

    def test_online_final_response_url_mismatch_fails(self) -> None:
        """Reject and safely report a response from a different URL."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'base: "{base}"\n')
        redirected_url = "https://example.com/private-redirect-target"

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = _TestResponse(
                b"pinned bytes",
                redirected_url,
            )
            diagnostic = checker.check_harness_file(path, online=True)[0]

        self.assertIn(
            "final response URL is missing or differs from pinned base URL",
            diagnostic,
        )
        self.assertIn("code.yaml", diagnostic)
        self.assertNotIn(redirected_url, diagnostic)

    def test_online_missing_final_response_url_fails(self) -> None:
        """Reject responses that do not expose a final URL."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'base: "{base}"\n')

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = io.BytesIO(b"pinned bytes")
            diagnostic = checker.check_harness_file(path, online=True)[0]

        self.assertIn("final response URL", diagnostic)
        self.assertIn("code.yaml", diagnostic)

    def test_online_non_string_final_response_url_fails(self) -> None:
        """Reject non-string final URLs even when a URL attribute is present."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        fetch_url = base.rsplit("#", maxsplit=1)[0]
        path = self.write_harness(f'base: "{base}"\n')
        response = _TestResponse(b"pinned bytes", object())
        response.url = fetch_url

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = response
            diagnostic = checker.check_harness_file(path, online=True)[0]

        self.assertIn("final response URL", diagnostic)
        self.assertIn("code.yaml", diagnostic)

    def test_online_response_read_deadline_fails(self) -> None:
        """Fail when reading the response exceeds the total deadline."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'base: "{base}"\n')
        current_time = [0.0]

        class SlowResponse(_TestResponse):
            def read1(self, size: int = -1) -> bytes:
                """Advance simulated time so the total-read deadline expires."""
                current_time[0] += checker.NETWORK_READ_DEADLINE_SECONDS + 1
                return super().read1(size)

        with (
            patch.object(checker, "monotonic", side_effect=lambda: current_time[0]),
            patch.object(checker.urllib.request, "build_opener") as build_opener,
        ):
            build_opener.return_value.open.return_value = SlowResponse(
                b"pinned bytes",
                base.rsplit("#", maxsplit=1)[0],
            )
            diagnostic = checker.check_harness_file(path, online=True)[0]

        self.assertIn("response read exceeded", diagnostic)

    def test_malformed_url_is_rejected_before_online_fetch(self) -> None:
        """Reject malformed base URLs before opening a network connection."""
        path = self.write_harness(
            'base: "https://example.com/not-a-pinned-harness.yaml"\n'
        )

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            diagnostic = checker.check_harness_file(path, online=True)[0]

        self.assertIn("base must be", diagnostic)
        build_opener.assert_not_called()

    def test_cli_scans_yaml_and_yml_files_and_defaults_to_offline(self) -> None:
        """Validate discovered YAML and YML files offline by default."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        self.write_harness(
            f'base: "{base}"\n'
            "pre_script: scripts/pre.sh\n"
            "post_script: scripts/post.sh\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n"
        )
        included = self.harness_dir / "included.yml"
        included.write_text(
            f'base: "{base}"\n'
            "pre_script: scripts/pre.sh\n"
            "post_script: scripts/post.sh\n",
            encoding="utf-8",
        )
        _write_empty_lock(self.root, self.path, included)

        stdout = io.StringIO()
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(os.environ, {"CI": "true"}),
            patch.object(checker.urllib.request, "build_opener") as build_opener,
            contextlib.redirect_stdout(stdout),
        ):
            result = checker.main([])

        self.assertEqual(0, result)
        self.assertIn("Validated 2 harness file(s)", stdout.getvalue())
        self.assertIn("offline structure", stdout.getvalue())
        build_opener.assert_not_called()

    def test_cli_online_if_ci_stays_offline_when_ci_is_false(self) -> None:
        """Keep CI-only verification offline unless CI is exactly true."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        self.write_harness(
            f'base: "{base}"\n'
            "pre_script: scripts/pre.sh\n"
            "post_script: scripts/post.sh\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n"
        )
        _write_empty_lock(self.root, self.path)
        stdout = io.StringIO()

        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(os.environ, {"CI": "false"}),
            patch.object(checker.urllib.request, "build_opener") as build_opener,
            contextlib.redirect_stdout(stdout),
        ):
            result = checker.main(["--online-if-ci"])

        self.assertEqual(0, result)
        self.assertIn("offline structure", stdout.getvalue())
        build_opener.assert_not_called()

    def test_cli_online_if_ci_stays_offline_when_ci_is_unset(self) -> None:
        """Keep CI-only verification offline when CI is not defined."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        self.write_harness(
            f'base: "{base}"\n'
            "pre_script: scripts/pre.sh\n"
            "post_script: scripts/post.sh\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n"
        )
        _write_empty_lock(self.root, self.path)
        stdout = io.StringIO()

        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(os.environ),
            patch.object(checker.urllib.request, "build_opener") as build_opener,
            contextlib.redirect_stdout(stdout),
        ):
            os.environ.pop("CI", None)
            self.assertNotIn("CI", os.environ)
            result = checker.main(["--online-if-ci"])

        self.assertEqual(0, result)
        self.assertIn("offline structure", stdout.getvalue())
        build_opener.assert_not_called()

    def test_cli_online_if_ci_verifies_hash_when_ci_is_true(self) -> None:
        """Verify pinned bytes for a case-insensitive CI=true."""
        response_bytes = b"pinned bytes"
        digest = hashlib.sha256(response_bytes).hexdigest()
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + digest
        )
        self.write_harness(
            f'base: "{base}"\n'
            "pre_script: scripts/pre.sh\n"
            "post_script: scripts/post.sh\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n"
        )
        _write_empty_lock(self.root, self.path)
        fetch_url = base.rsplit("#", maxsplit=1)[0]
        stdout = io.StringIO()

        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(os.environ, {"CI": "TrUe"}),
            patch.object(checker.urllib.request, "build_opener") as build_opener,
            contextlib.redirect_stdout(stdout),
        ):
            opener = build_opener.return_value
            opener.open.side_effect = lambda *args, **kwargs: _TestResponse(
                response_bytes, fetch_url
            )
            result = checker.main(["--online-if-ci"])

        self.assertEqual(0, result)
        self.assertIn("online integrity", stdout.getvalue())
        self.assertEqual(1, build_opener.call_count)
        self.assertIsInstance(
            build_opener.call_args.args[0], checker._NoRedirectHandler
        )
        self.assertEqual(1, opener.open.call_count)
        opener.open.assert_called_with(
            fetch_url,
            timeout=checker.NETWORK_TIMEOUT_SECONDS,
        )

    def test_cli_online_fetches_discovered_harness_files(self) -> None:
        """Fetch discovered harness files when online mode is requested."""
        response_bytes = b"pinned bytes"
        digest = hashlib.sha256(response_bytes).hexdigest()
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "harness/code.yaml#sha256=" + digest
        )
        self.write_harness(
            f'base: "{base}"\n'
            "pre_script: scripts/pre.sh\n"
            "post_script: scripts/post.sh\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n"
        )
        _write_empty_lock(self.root, self.path)
        fetch_url = base.rsplit("#", maxsplit=1)[0]
        stdout = io.StringIO()

        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(os.environ, {"CI": "false"}),
            patch.object(checker.urllib.request, "build_opener") as build_opener,
            contextlib.redirect_stdout(stdout),
        ):
            opener = build_opener.return_value
            opener.open.side_effect = lambda *args, **kwargs: _TestResponse(
                response_bytes, fetch_url
            )
            result = checker.main(["--online"])

        self.assertEqual(0, result)
        self.assertIn("online integrity", stdout.getvalue())
        self.assertEqual(1, opener.open.call_count)
        opener.open.assert_called_with(
            fetch_url,
            timeout=checker.NETWORK_TIMEOUT_SECONDS,
        )


class LocalFileReferenceIntegrityTests(unittest.TestCase):
    """Tests for local agent/script/policy file references (issue #721)."""

    def setUp(self) -> None:
        """Create an isolated .fullsend/ directory for each test."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.harness_dir = self.root / ".fullsend" / "harness"
        self.harness_dir.mkdir(parents=True)

    def write_harness(self, content: str, filename: str = "code.yaml") -> Path:
        """Write one harness entry and return its path."""
        target_path = self.harness_dir / filename
        target_path.write_text(content, encoding="utf-8")
        return target_path

    def write_local_file(self, relative_path: str) -> Path:
        """Create one file relative to .fullsend/ and return its path."""
        target_path = self.harness_dir.parent / relative_path
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text("", encoding="utf-8")
        return target_path

    def test_missing_agent_file_is_rejected(self) -> None:
        """Reject a harness naming an agent file that does not exist."""
        path = self.write_harness("agent: agents/nonexistent.md\n")

        diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("agent", diagnostics[0])
        self.assertIn("agents/nonexistent.md", diagnostics[0])

    def test_missing_pre_script_file_is_rejected(self) -> None:
        """Reject a harness naming a pre_script file that does not exist."""
        path = self.write_harness("pre_script: scripts/nonexistent.sh\n")

        diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("pre_script", diagnostics[0])
        self.assertIn("scripts/nonexistent.sh", diagnostics[0])

    def test_missing_post_script_file_is_rejected(self) -> None:
        """Reject a harness naming a post_script file that does not exist."""
        path = self.write_harness("post_script: scripts/nonexistent.sh\n")

        diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("post_script", diagnostics[0])
        self.assertIn("scripts/nonexistent.sh", diagnostics[0])

    def test_missing_local_policy_file_is_rejected(self) -> None:
        """Reject a harness naming a local (non-URL) policy file that is absent.

        This is the exact PR #708 failure mode this issue reports: a
        standalone harness's `policy: policies/base.yaml` resolved against
        `.fullsend/` to a file that did not exist, passing every offline
        gate check and failing only at `fullsend lint`/`fullsend run` time.
        """
        path = self.write_harness('policy: "policies/base.yaml"\n')

        diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("policy", diagnostics[0])
        self.assertIn("policies/base.yaml", diagnostics[0])

    def test_existing_local_references_pass_without_error(self) -> None:
        """Accept agent/pre_script/post_script/policy references that exist."""
        self.write_local_file("agents/coordinator.md")
        self.write_local_file("scripts/pre.sh")
        self.write_local_file("scripts/post.sh")
        self.write_local_file("policies/base.yaml")
        path = self.write_harness(
            "agent: agents/coordinator.md\n"
            "pre_script: scripts/pre.sh\n"
            "post_script: scripts/post.sh\n"
            'policy: "policies/base.yaml"\n'
        )

        self.assertEqual(
            [],
            checker.check_harness_local_file_references(
                path, harness_root=self.harness_dir
            ),
        )

    def test_remote_pinned_policy_url_is_not_checked_locally(self) -> None:
        """Skip a remote pinned ``policy:`` URL -- it has no local file to check."""
        policy_url = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/"
            "policies/base.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'policy: "{policy_url}"\n')

        self.assertEqual(
            [],
            checker.check_harness_local_file_references(
                path, harness_root=self.harness_dir
            ),
        )

    def test_absent_fields_report_no_diagnostics(self) -> None:
        """Do not require agent/pre_script/post_script/policy to be set.

        Other checks (e.g. check_coordinator_privilege_levels) enforce which
        fields a given harness shape requires; this check only verifies
        existence for fields that are actually set.
        """
        path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            "v0.58.0/harness/code.yaml#sha256=" + "a" * 64 + '"\n'
        )

        self.assertEqual(
            [],
            checker.check_harness_local_file_references(
                path, harness_root=self.harness_dir
            ),
        )

    def test_nested_field_is_not_treated_as_top_level(self) -> None:
        """Ignore an indented agent/pre_script/post_script/policy key.

        Only a column-0 key is a top-level declaration, mirroring
        _parse_agent_field's existing convention.
        """
        path = self.write_harness(
            "env:\n  default:\n    agent: agents/nonexistent.md\n"
        )

        self.assertEqual(
            [],
            checker.check_harness_local_file_references(
                path, harness_root=self.harness_dir
            ),
        )

    def test_check_harness_file_surfaces_missing_local_reference(self) -> None:
        """check_harness_file includes the missing-local-reference diagnostic."""
        path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            "v0.58.0/harness/code.yaml#sha256=" + "a" * 64 + '"\n'
            "pre_script: scripts/nonexistent.sh\n"
        )

        diagnostics = checker.check_harness_file(path, harness_root=self.harness_dir)

        self.assertTrue(
            any(
                "pre_script" in diagnostic and "scripts/nonexistent.sh" in diagnostic
                for diagnostic in diagnostics
            ),
            f"Expected missing pre_script diagnostic, got: {diagnostics}",
        )

    def test_quoted_reference_with_hash_preserves_full_value(self) -> None:
        """A quoted value's literal ``#`` is not mistaken for a comment.

        Splitting on ``#`` before stripping quotes truncated a quoted
        reference at the first literal ``#`` (issue #851, observation N3).
        The missing-file diagnostic must name the full, untruncated value.
        """
        path = self.write_harness('agent: "agents/test#agent.md" # trailing comment\n')

        diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("agents/test#agent.md", diagnostics[0])

    def test_absolute_reference_path_is_rejected(self) -> None:
        """An absolute local reference is rejected without a filesystem probe.

        Joining an absolute value directly let a harness probe for the
        existence of an arbitrary file outside ``.fullsend/`` (issue #851,
        observation N3).
        """
        path = self.write_harness("agent: /etc/passwd\n")

        diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("agent", diagnostics[0])
        self.assertIn("outside", diagnostics[0])
        self.assertIn("/etc/passwd", diagnostics[0])

    def test_path_traversal_outside_harness_root_parent_is_rejected(self) -> None:
        """A ``../`` reference that escapes ``.fullsend/`` is rejected.

        A relative value is still joined to ``harness_root.parent``, so a
        containment check is required in addition to the absolute-path
        rejection (issue #851, observation N3).
        """
        path = self.write_harness("pre_script: ../../etc/shadow\n")

        diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("pre_script", diagnostics[0])
        self.assertIn("outside", diagnostics[0])

    def test_duplicate_top_level_agent_entries_are_rejected(self) -> None:
        """A duplicate top-level ``agent:`` key is diagnosed, not silently kept.

        Previously the second declaration was silently ignored and the
        first value kept (issue #851, observation N1).
        """
        path = self.write_harness("agent: agents/first.md\nagent: agents/second.md\n")

        diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("duplicate top-level agent entries", diagnostics[0])

    def test_duplicate_top_level_agent_entries_mixed_quotes_are_rejected(
        self,
    ) -> None:
        """A duplicate top-level ``agent:`` key is rejected across quote styles.

        ``_parse_top_level_scalar_fields`` normalizes key names before
        comparing them for duplicates, so a bare ``agent:`` followed by a
        quoted ``"agent":`` must be diagnosed the same way two bare
        declarations are (issue #920, following up on #851/#902).
        """
        path = self.write_harness('agent: agents/first.md\n"agent": agents/second.md\n')

        diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("duplicate top-level agent entries", diagnostics[0])

    def test_parse_agent_field_quoted_and_duplicate(self) -> None:
        """_parse_agent_field parses quoted keys and drops duplicate entries.

        Direct unit tests for ``_parse_agent_field`` (issue #920, following
        up on #851/#902): it delegates to
        ``_parse_top_level_scalar_fields``, so this asserts it parses both
        quote styles and returns ``None`` on a duplicate top-level
        ``agent:`` declaration, matching the drop-on-duplicate contract
        documented in its docstring.
        """
        self.assertEqual(
            "agents/custom.md",
            checker._parse_agent_field('"agent": agents/custom.md\n'),
        )
        self.assertEqual(
            "agents/custom.md",
            checker._parse_agent_field("'agent': agents/custom.md\n"),
        )
        self.assertIsNone(
            checker._parse_agent_field("agent: first.md\nagent: second.md\n")
        )
        self.assertIsNone(
            checker._parse_agent_field('agent: first.md\n"agent": second.md\n')
        )

    def test_quoted_keys_and_spaced_colon_are_parsed(self) -> None:
        """Quoted keys and whitespace before the colon are matched.

        The bare-key-only parser missed ``"agent":``, ``'policy':``, and
        ``key : value`` (issue #851, observation N2).
        """
        self.write_local_file("agents/valid.md")
        self.write_local_file("scripts/valid.sh")
        path = self.write_harness(
            "\"agent\" : agents/valid.md\n'pre_script': scripts/valid.sh\n"
        )

        self.assertEqual(
            [],
            checker.check_harness_local_file_references(
                path, harness_root=self.harness_dir
            ),
        )

    def test_quoted_key_missing_reference_is_rejected(self) -> None:
        """A quoted key naming a missing file is still checked for existence."""
        path = self.write_harness("'policy': policies/missing.yaml\n")

        diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("policy", diagnostics[0])
        self.assertIn("policies/missing.yaml", diagnostics[0])


class StandaloneHostFilesIntegrityTests(unittest.TestCase):
    """Tests for standalone harness host_files validation (issue #961)."""

    def setUp(self) -> None:
        """Create an isolated .fullsend/ directory for each test."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.harness_dir = self.root / ".fullsend" / "harness"
        self.harness_dir.mkdir(parents=True)

    def write_harness(
        self, content: str, filename: str = "protobot-coordinator.yaml"
    ) -> Path:
        """Write one harness entry and return its path."""
        target_path = self.harness_dir / filename
        target_path.write_text(content, encoding="utf-8")
        return target_path

    def write_local_file(self, relative_path: str) -> Path:
        """Create one file relative to .fullsend/ and return its path."""
        target_path = self.harness_dir.parent / relative_path
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text("", encoding="utf-8")
        return target_path

    def test_missing_host_file_is_rejected(self) -> None:
        """Reject a standalone harness naming a non-optional host_files src that is absent."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "host_files:\n"
            "  - src: env/missing.env\n"
            "    dest: /sandbox/workspace/.env.d/missing.env\n"
        )

        diagnostics = checker.check_standalone_host_files(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("host_files[0].src", diagnostics[0])
        self.assertIn("references a file that does not exist", diagnostics[0])
        self.assertIn("env/missing.env", diagnostics[0])

    def test_existing_host_file_passes(self) -> None:
        """Accept a standalone harness naming a host_files src that exists."""
        self.write_local_file("env/gcp-vertex.env")
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "host_files:\n"
            "  - src: env/gcp-vertex.env\n"
            "    dest: /sandbox/workspace/.env.d/gcp-vertex.env\n"
        )

        self.assertEqual(
            [],
            checker.check_standalone_host_files(path, harness_root=self.harness_dir),
        )

    def test_optional_missing_host_file_is_skipped(self) -> None:
        """Skip missing host_files entries that declare optional: true."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "host_files:\n"
            "  - src: env/optional.env\n"
            "    dest: /sandbox/workspace/.env.d/optional.env\n"
            "    optional: true\n"
        )

        self.assertEqual(
            [],
            checker.check_standalone_host_files(path, harness_root=self.harness_dir),
        )

    def test_var_expansion_host_file_is_skipped(self) -> None:
        """Skip host_files entries that use ${VAR} runner expansion."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "host_files:\n"
            "  - src: ${GOOGLE_APPLICATION_CREDENTIALS}\n"
            "    dest: /tmp/.gcp-credentials.json\n"
        )

        self.assertEqual(
            [],
            checker.check_standalone_host_files(path, harness_root=self.harness_dir),
        )

    def test_harness_with_base_is_skipped(self) -> None:
        """Harnesses declaring a top-level base compose host_files from upstream and are skipped."""
        path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/harness/retro.yaml#sha256=3e384fb6fbf87663e673472bad43486082b6ff1e7379904e1e9229deb5a2aa5e"\n'
            "host_files:\n"
            "  - src: env/missing.env\n"
            "    dest: /sandbox/workspace/.env.d/missing.env\n",
            filename="retro.yaml",
        )

        self.assertEqual(
            [],
            checker.check_standalone_host_files(path, harness_root=self.harness_dir),
        )

    def test_absolute_host_file_path_is_rejected(self) -> None:
        """Reject host_files src referencing an absolute path outside .fullsend."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "host_files:\n"
            "  - src: /etc/shadow\n"
            "    dest: /sandbox/workspace/.env.d/shadow\n"
        )

        diagnostics = checker.check_standalone_host_files(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("host_files[0].src", diagnostics[0])
        self.assertIn("references a path outside", diagnostics[0])

    def test_traversal_host_file_path_is_rejected(self) -> None:
        """Reject host_files src escaping .fullsend via parent directory traversal."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "host_files:\n"
            "  - src: ../../escaped.env\n"
            "    dest: /sandbox/workspace/.env.d/escaped.env\n"
        )

        diagnostics = checker.check_standalone_host_files(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("host_files[0].src", diagnostics[0])
        self.assertIn("references a path outside", diagnostics[0])

    def test_malformed_host_files_diagnostics(self) -> None:
        """Report diagnostics when host_files or its entries are malformed."""
        not_a_list = self.write_harness(
            "role: retro\nhost_files: 'not-a-list'\n", filename="bad1.yaml"
        )
        self.assertTrue(
            any(
                "host_files must be a list" in d
                for d in checker.check_standalone_host_files(
                    not_a_list, harness_root=self.harness_dir
                )
            )
        )

        not_a_mapping = self.write_harness(
            "role: retro\nhost_files:\n  - 'not-a-mapping'\n", filename="bad2.yaml"
        )
        self.assertTrue(
            any(
                "host_files[0] must be a mapping" in d
                for d in checker.check_standalone_host_files(
                    not_a_mapping, harness_root=self.harness_dir
                )
            )
        )

        missing_src = self.write_harness(
            "role: retro\nhost_files:\n  - dest: /tmp/foo\n", filename="bad3.yaml"
        )
        self.assertTrue(
            any(
                "host_files[0] missing required src" in d
                for d in checker.check_standalone_host_files(
                    missing_src, harness_root=self.harness_dir
                )
            )
        )

        empty_src = self.write_harness(
            "role: retro\nhost_files:\n  - src: '   '\n", filename="bad4.yaml"
        )
        self.assertTrue(
            any(
                "host_files[0] missing required src" in d
                for d in checker.check_standalone_host_files(
                    empty_src, harness_root=self.harness_dir
                )
            )
        )

        non_string_src = self.write_harness(
            "role: retro\nhost_files:\n  - src: 12345\n", filename="bad5.yaml"
        )
        self.assertTrue(
            any(
                "host_files[0].src must be a string" in d
                for d in checker.check_standalone_host_files(
                    non_string_src, harness_root=self.harness_dir
                )
            )
        )

    def test_check_harness_file_surfaces_host_files_diagnostic(self) -> None:
        """check_harness_file includes check_standalone_host_files diagnostics."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "pre_script: scripts/pre-protobot-coordinator.sh\n"
            "post_script: scripts/post-protobot-coordinator.sh\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n"
            "host_files:\n"
            "  - src: env/missing.env\n"
            "    dest: /sandbox/workspace/.env.d/missing.env\n"
        )
        self.write_local_file("agents/protobot-coordinator.md")
        self.write_local_file("scripts/pre-protobot-coordinator.sh")
        self.write_local_file("scripts/post-protobot-coordinator.sh")

        diagnostics = checker.check_harness_file(path, harness_root=self.harness_dir)

        self.assertTrue(
            any(
                "host_files[0].src references a file that does not exist" in d
                for d in diagnostics
            ),
            f"Expected host_files diagnostic, got: {diagnostics}",
        )


class CoordinatorWifHostFilesIntegrityTests(unittest.TestCase):
    """Tests for coordinator ADR-0006 WIF host_files validation (issue #964)."""

    def setUp(self) -> None:
        """Create an isolated .fullsend/ directory for each test."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.harness_dir = self.root / ".fullsend" / "harness"
        self.harness_dir.mkdir(parents=True)

    def write_harness(
        self, content: str, filename: str = "protobot-coordinator.yaml"
    ) -> Path:
        """Write one harness entry and return its path."""
        target_path = self.harness_dir / filename
        target_path.write_text(content, encoding="utf-8")
        return target_path

    def write_local_file(self, relative_path: str) -> Path:
        """Create one file relative to .fullsend/ and return its path."""
        target_path = self.harness_dir.parent / relative_path
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text("", encoding="utf-8")
        return target_path

    def test_missing_all_wif_entries_is_rejected(self) -> None:
        """Reject a coordinator harness declaring no host_files at all."""
        path = self.write_harness(
            "role: retro\nagent: agents/protobot-coordinator.md\n"
        )

        diagnostics = checker.check_coordinator_wif_host_files(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("host_files is missing required ADR-0006 WIF", diagnostics[0])
        self.assertIn("env/gcp-vertex.env", diagnostics[0])
        self.assertIn("${GOOGLE_APPLICATION_CREDENTIALS}", diagnostics[0])
        self.assertIn("${GCP_OIDC_TOKEN_FILE}", diagnostics[0])

    def test_missing_one_wif_entry_is_rejected(self) -> None:
        """Reject a coordinator harness missing exactly one required entry."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "host_files:\n"
            "  - src: env/gcp-vertex.env\n"
            "    dest: /sandbox/workspace/.env.d/gcp-vertex.env\n"
            "    expand: true\n"
            "  - src: ${GOOGLE_APPLICATION_CREDENTIALS}\n"
            "    dest: /tmp/.gcp-credentials.json\n"
            "    optional: true\n"
        )

        diagnostics = checker.check_coordinator_wif_host_files(
            path, harness_root=self.harness_dir
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("${GCP_OIDC_TOKEN_FILE}", diagnostics[0])
        self.assertNotIn("env/gcp-vertex.env,", diagnostics[0])
        self.assertNotIn("${GOOGLE_APPLICATION_CREDENTIALS},", diagnostics[0])

    def test_all_wif_entries_present_passes(self) -> None:
        """Accept a coordinator harness declaring all three required entries."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "host_files:\n"
            "  - src: env/gcp-vertex.env\n"
            "    dest: /sandbox/workspace/.env.d/gcp-vertex.env\n"
            "    expand: true\n"
            "  - src: ${GOOGLE_APPLICATION_CREDENTIALS}\n"
            "    dest: /tmp/.gcp-credentials.json\n"
            "    optional: true\n"
            "  - src: ${GCP_OIDC_TOKEN_FILE}\n"
            "    dest: /sandbox/workspace/.gcp-oidc-token\n"
            "    optional: true\n"
        )

        self.assertEqual(
            [],
            checker.check_coordinator_wif_host_files(
                path, harness_root=self.harness_dir
            ),
        )

    def test_non_coordinator_harness_skips_check(self) -> None:
        """A non-coordinator harness name is not held to the WIF requirement."""
        path = self.write_harness(
            "role: retro\nagent: agents/retro.md\n", filename="retro.yaml"
        )

        self.assertEqual(
            [],
            checker.check_coordinator_wif_host_files(
                path, harness_root=self.harness_dir
            ),
        )

    def test_coordinator_harness_with_base_is_skipped(self) -> None:
        """A base-backed coordinator harness inherits host_files from upstream and is skipped."""
        path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/harness/retro.yaml#sha256=3e384fb6fbf87663e673472bad43486082b6ff1e7379904e1e9229deb5a2aa5e"\n'
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n",
            filename="protobot-coordinator.yaml",
        )

        self.assertEqual(
            [],
            checker.check_coordinator_wif_host_files(
                path, harness_root=self.harness_dir
            ),
        )

    def test_real_protobot_coordinator_wif_host_files_pass(self) -> None:
        """The committed protobot-coordinator.yaml declares all three WIF entries."""
        real_coordinator = (
            checker.REPO_ROOT / checker.HARNESS_DIRECTORY / "protobot-coordinator.yaml"
        )

        self.assertEqual(
            [],
            checker.check_coordinator_wif_host_files(
                real_coordinator,
                harness_root=checker.REPO_ROOT / checker.HARNESS_DIRECTORY,
            ),
        )

    def test_check_harness_file_surfaces_coordinator_wif_diagnostic(self) -> None:
        """check_harness_file includes check_coordinator_wif_host_files diagnostics."""
        path = self.write_harness(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "pre_script: scripts/pre-protobot-coordinator.sh\n"
            "post_script: scripts/post-protobot-coordinator.sh\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n"
            "host_files:\n"
            "  - src: env/gcp-vertex.env\n"
            "    dest: /sandbox/workspace/.env.d/gcp-vertex.env\n"
            "    expand: true\n"
        )
        self.write_local_file("agents/protobot-coordinator.md")
        self.write_local_file("scripts/pre-protobot-coordinator.sh")
        self.write_local_file("scripts/post-protobot-coordinator.sh")
        self.write_local_file("env/gcp-vertex.env")

        diagnostics = checker.check_harness_file(path, harness_root=self.harness_dir)

        self.assertTrue(
            any(
                "host_files is missing required ADR-0006 WIF credential entries" in d
                for d in diagnostics
            ),
            f"Expected coordinator WIF diagnostic, got: {diagnostics}",
        )


class AgentFrontmatterIntegrityTests(unittest.TestCase):
    """Tests for .fullsend/agents/*.md frontmatter validation (issue #748)."""

    def setUp(self) -> None:
        """Create isolated harness and agent directories for each test."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.harness_dir = self.root / ".fullsend" / "harness"
        self.agent_dir = self.root / ".fullsend" / "agents"
        self.harness_dir.mkdir(parents=True)
        self.agent_dir.mkdir(parents=True)

    def write_read_runtime_harness(
        self,
        agent_filename: str = "protobot-coordinator.md",
        harness_filename: str = "protobot-coordinator.yaml",
    ) -> Path:
        """Write a standalone-style harness naming agent_filename under runtime: read."""
        path = self.harness_dir / harness_filename
        path.write_text(
            "role: retro\n"
            f"agent: agents/{agent_filename}\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            encoding="utf-8",
        )
        return path

    def write_agent(
        self, content: str, filename: str = "protobot-coordinator.md"
    ) -> Path:
        """Write one agent definition file and return its path."""
        path = self.agent_dir / filename
        path.write_text(content, encoding="utf-8")
        return path

    def test_valid_coordinator_agent_frontmatter_passes(self) -> None:
        """protobot-coordinator.md with tools: Read, Write under runtime: read passes."""
        self.write_read_runtime_harness()
        path = self.write_agent(
            "---\n"
            "name: protobot-coordinator\n"
            "description: Snapshot-only planning judgment.\n"
            "tools: Read, Write\n"
            "---\n\n# protobot-coordinator agent\n"
        )

        self.assertEqual(
            [], checker.check_agent_frontmatter(path, harness_root=self.harness_dir)
        )

    def test_missing_frontmatter_rejected(self) -> None:
        """Agent markdown lacking YAML frontmatter delimiters is rejected."""
        self.write_read_runtime_harness()
        path = self.write_agent(
            "# protobot-coordinator agent\n\nNo frontmatter here.\n"
        )

        diagnostics = checker.check_agent_frontmatter(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any("missing YAML frontmatter delimiter" in d for d in diagnostics),
            f"Expected missing frontmatter diagnostic, got: {diagnostics}",
        )

    def test_missing_closing_delimiter_rejected(self) -> None:
        """Agent markdown with an opening but no closing '---' is rejected."""
        path = self.write_agent("---\nname: x\ndescription: y\ntools: Read\n")

        diagnostics = checker.check_agent_frontmatter(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any("missing closing YAML frontmatter delimiter" in d for d in diagnostics),
            f"Expected missing closing delimiter diagnostic, got: {diagnostics}",
        )

    def test_indented_opening_delimiter_rejected(self) -> None:
        """An indented opening '   ---' is rejected as missing frontmatter."""
        path = self.write_agent(
            "   ---\nname: x\ndescription: y\ntools: Read\n---\nbody\n"
        )

        diagnostics = checker.check_agent_frontmatter(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any("missing YAML frontmatter delimiter" in d for d in diagnostics),
            f"Expected missing frontmatter diagnostic, got: {diagnostics}",
        )

    def test_indented_closing_delimiter_rejected(self) -> None:
        """An indented closing '   ---' is rejected as a missing closing delimiter."""
        path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read\n   ---\nbody\n"
        )

        diagnostics = checker.check_agent_frontmatter(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any("missing closing YAML frontmatter delimiter" in d for d in diagnostics),
            f"Expected missing closing delimiter diagnostic, got: {diagnostics}",
        )

    def test_column_zero_delimiters_accepted(self) -> None:
        """A valid agent file with column-0 delimiters passes."""
        self.write_read_runtime_harness()
        path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read\n---\nbody\n"
        )

        self.assertEqual(
            [], checker.check_agent_frontmatter(path, harness_root=self.harness_dir)
        )

    def test_missing_or_empty_tools_rejected(self) -> None:
        """Frontmatter missing 'tools' or with an empty list/string is rejected."""
        for frontmatter_body in (
            "name: x\ndescription: y\n",
            "name: x\ndescription: y\ntools: []\n",
            "name: x\ndescription: y\ntools: ''\n",
            "name: x\ndescription: y\ntools: ', ,'\n",
        ):
            with self.subTest(frontmatter_body=frontmatter_body):
                path = self.write_agent(f"---\n{frontmatter_body}---\nbody\n")
                diagnostics = checker.check_agent_frontmatter(
                    path, harness_root=self.harness_dir
                )
                self.assertTrue(
                    diagnostics,
                    f"Expected a diagnostic for {frontmatter_body!r}, got none",
                )
                self.assertTrue(
                    any("tools" in d for d in diagnostics),
                    f"Expected a 'tools' diagnostic for {frontmatter_body!r}, got: "
                    f"{diagnostics}",
                )

    def test_missing_name_or_description_rejected(self) -> None:
        """Frontmatter missing 'name' or 'description' is rejected."""
        path = self.write_agent("---\ntools: Read\n---\nbody\n")

        diagnostics = checker.check_agent_frontmatter(
            path, harness_root=self.harness_dir
        )
        self.assertEqual(1, len(diagnostics))
        self.assertIn("name", diagnostics[0])
        self.assertIn("description", diagnostics[0])

    def test_unauthorized_mutation_tools_rejected_for_read_runtime(self) -> None:
        """Agent under runtime: read harness declaring 'bash' or 'edit' is rejected."""
        self.write_read_runtime_harness()
        for tools_value in ("Read, Bash", "Read, Edit", "Bash, Edit"):
            with self.subTest(tools_value=tools_value):
                path = self.write_agent(
                    f"---\nname: x\ndescription: y\ntools: {tools_value}\n---\nbody\n"
                )
                diagnostics = checker.check_agent_frontmatter(
                    path, harness_root=self.harness_dir
                )
                self.assertTrue(
                    any(
                        "not permitted under privilege_levels.runtime: read" in d
                        for d in diagnostics
                    ),
                    f"Expected a mutation-tool diagnostic for {tools_value!r}, got: "
                    f"{diagnostics}",
                )

    def test_unrecognized_tool_rejected_for_read_runtime(self) -> None:
        """A tool outside the read-runtime allowlist is rejected even if not bash/edit."""
        self.write_read_runtime_harness()
        path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Shell\n---\nbody\n"
        )

        diagnostics = checker.check_agent_frontmatter(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any("not on the read-runtime allowlist" in d for d in diagnostics),
            f"Expected an unrecognized-tool diagnostic, got: {diagnostics}",
        )

    def test_write_alone_is_allowed_for_read_runtime(self) -> None:
        """'write' is not treated as a disallowed mutation tool by itself."""
        self.write_read_runtime_harness()
        path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Write\n---\nbody\n"
        )

        self.assertEqual(
            [], checker.check_agent_frontmatter(path, harness_root=self.harness_dir)
        )

    def test_mutation_tools_allowed_when_runtime_is_not_read(self) -> None:
        """An agent whose harness does not declare runtime: read is unrestricted."""
        path = self.harness_dir / "write-agent.yaml"
        path.write_text(
            "role: retro\n"
            "agent: agents/write-agent.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: write\n"
            "  post_script: write\n",
            encoding="utf-8",
        )
        agent_path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Write, Edit, Bash\n---\nbody\n",
            filename="write-agent.md",
        )

        self.assertEqual(
            [],
            checker.check_agent_frontmatter(agent_path, harness_root=self.harness_dir),
        )

    def test_unreferenced_agent_file_surfaces_diagnostic(self) -> None:
        """An agent file with no harness naming it is rejected as unreferenced.

        Replaces the earlier fail-open expectation (issue #814): an orphaned
        agent definition serves no operational purpose and must be rejected
        outright, even though its tools would otherwise be unrestricted.
        """
        path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Write, Edit, Bash\n---\nbody\n",
            filename="orphan.md",
        )

        diagnostics = checker.check_agent_frontmatter(
            path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any(
                "orphan.md" in d and "not referenced by any harness" in d
                for d in diagnostics
            ),
            f"Expected an unreferenced-agent diagnostic, got: {diagnostics}",
        )

    def test_agent_harness_without_privilege_levels_fails_closed(self) -> None:
        """A harness declaring agent: without local privilege_levels fails closed.

        The offline gate makes no network call, so it cannot resolve a
        base-inherited privilege_levels block (issue #814). A harness that
        declares a local agent: must declare local privilege_levels
        alongside it, or the gate reports a diagnostic instead of silently
        treating the agent's tools as unrestricted.
        """
        path = self.harness_dir / "based-agent.yaml"
        path.write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            "v1.0.0/harness/code.yaml#sha256=" + "a" * 64 + '"\n'
            "agent: agents/based-agent.md\n",
            encoding="utf-8",
        )
        agent_path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Write, Edit, Bash\n---\nbody\n",
            filename="based-agent.md",
        )

        diagnostics = checker.check_agent_frontmatter(
            agent_path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any(
                "declares agent: but no local privilege_levels" in d
                for d in diagnostics
            ),
            f"Expected a fail-closed privilege_levels diagnostic, got: {diagnostics}",
        )
        # The orphan agent's mutation tools are not independently confirmed
        # safe -- the gate fails on the missing privilege_levels block
        # rather than resolving a runtime and evaluating tools against it.
        self.assertFalse(
            any("not referenced by any harness" in d for d in diagnostics),
            f"Expected the agent to be treated as referenced, got: {diagnostics}",
        )

    def test_agent_named_by_multiple_harnesses_restricts_on_any_read_runtime(
        self,
    ) -> None:
        """Tool restriction applies if any naming harness resolves runtime: read.

        Covers the multi-harness case from issue #814: one agent named by a
        runtime: write harness and a runtime: read harness is restricted,
        because at least one naming harness resolves runtime: read.
        """
        agent_path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
            filename="shared-agent.md",
        )
        (self.harness_dir / "writer.yaml").write_text(
            "role: retro\n"
            "agent: agents/shared-agent.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: write\n"
            "  post_script: write\n",
            encoding="utf-8",
        )
        (self.harness_dir / "reader.yaml").write_text(
            "role: retro\n"
            "agent: agents/shared-agent.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            encoding="utf-8",
        )

        diagnostics = checker.check_agent_frontmatter(
            agent_path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any("mutation tool(s) bash" in d for d in diagnostics),
            f"Expected restriction from the read-runtime harness, got: {diagnostics}",
        )

    def test_misspelled_agent_reference_surfaces_both_diagnostics(self) -> None:
        """A misspelled agent: path surfaces missing-file and unreferenced diagnostics.

        The harness's agent: field resolves to a file that does not exist, and
        the real agent file it meant to name is, separately, unreferenced by any
        harness (issue #814).
        """
        path = self.harness_dir / "typo.yaml"
        path.write_text(
            "role: retro\n"
            "agent: agents/typo-agent.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            encoding="utf-8",
        )
        agent_path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read\n---\nbody\n",
            filename="real-agent.md",
        )

        harness_diagnostics = checker.check_harness_local_file_references(
            path, harness_root=self.harness_dir
        )
        agent_diagnostics = checker.check_agent_frontmatter(
            agent_path, harness_root=self.harness_dir
        )

        self.assertTrue(
            any("agents/typo-agent.md" in d for d in harness_diagnostics),
            f"Expected a missing-file diagnostic on the harness, got: {harness_diagnostics}",
        )
        self.assertTrue(
            any("not referenced by any harness" in d for d in agent_diagnostics),
            f"Expected an unreferenced diagnostic on the real agent file, got: {agent_diagnostics}",
        )

    def test_tools_as_yaml_list_is_accepted(self) -> None:
        """A YAML list form of 'tools' is accepted alongside the comma-separated string form."""
        self.write_read_runtime_harness()
        path = self.write_agent(
            "---\nname: x\ndescription: y\ntools:\n  - Read\n  - Write\n---\nbody\n"
        )

        self.assertEqual(
            [], checker.check_agent_frontmatter(path, harness_root=self.harness_dir)
        )

    def test_discover_agent_files_finds_markdown_files(self) -> None:
        """discover_agent_files finds .md files in the configured agent directory."""
        path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read\n---\nbody\n"
        )

        files = checker.discover_agent_files(self.root)
        self.assertEqual([path], files)

    def test_check_agent_files_aggregates_diagnostics(self) -> None:
        """check_agent_files collects diagnostics across multiple agent files."""
        self.write_read_runtime_harness()
        good = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Write\n---\nbody\n"
        )
        bad = self.write_agent("no frontmatter\n", filename="bad.md")

        diagnostics = checker.check_agent_files(
            [good, bad], harness_root=self.harness_dir
        )
        self.assertEqual(1, len(diagnostics))
        self.assertIn("bad.md", diagnostics[0])

    def write_based_read_runtime_harness(
        self,
        agent_filename: str = "custom-agent.md",
        harness_filename: str = "custom-agent.yaml",
    ) -> Path:
        """Write a non-standalone harness with an explicit base pin and agent field.

        Used for main()-level tests instead of write_read_runtime_harness's
        standalone (base-less) "protobot-coordinator.yaml" form: main()'s
        taxonomy gate re-derives harness_root from the module-level
        REPO_ROOT default rather than the REPO_ROOT patched for the test,
        so a base-less standalone harness fixture spuriously trips the
        taxonomy gate under a patched REPO_ROOT. A harness with its own
        base pin avoids that unrelated pre-existing edge case while still
        exercising check_agent_files through main().
        """
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.harness_dir / harness_filename
        path.write_text(
            f'base: "{base}"\n'
            "pre_script: scripts/pre.sh\n"
            "post_script: scripts/post.sh\n"
            f"agent: agents/{agent_filename}\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            encoding="utf-8",
        )
        scripts_dir = self.root / ".fullsend" / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "pre.sh").write_text("", encoding="utf-8")
        (scripts_dir / "post.sh").write_text("", encoding="utf-8")
        return path

    def test_cli_main_validates_real_agent_files(self) -> None:
        """main() validates .fullsend/agents/*.md alongside harness files."""
        harness_path = self.write_based_read_runtime_harness()
        self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Write\n---\nbody\n",
            filename="custom-agent.md",
        )
        _write_empty_lock(self.root, harness_path)

        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main([])

        self.assertEqual(0, result)
        self.assertIn("Validated 1 agent definition file(s).", stdout.getvalue())
        self.assertEqual("", stderr.getvalue())

    def test_cli_main_reports_invalid_agent_file(self) -> None:
        """main() fails when an agent file has invalid frontmatter."""
        harness_path = self.write_based_read_runtime_harness()
        self.write_agent("no frontmatter at all\n", filename="custom-agent.md")
        _write_empty_lock(self.root, harness_path)

        stderr = io.StringIO()
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main([])

        self.assertEqual(1, result)
        self.assertIn("missing YAML frontmatter delimiter", stderr.getvalue())

    def test_cli_main_rejects_disallowed_tool_under_read_runtime(self) -> None:
        """main() rejects an agent declaring disallowed tools under runtime: read."""
        harness_path = self.write_based_read_runtime_harness()
        self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
            filename="custom-agent.md",
        )
        _write_empty_lock(self.root, harness_path)

        stderr = io.StringIO()
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main([])

        self.assertEqual(1, result)
        self.assertIn(
            "tools declares mutation tool(s) bash not permitted under privilege_levels.runtime: read",
            stderr.getvalue(),
        )

    def test_cli_main_rejects_unreferenced_agent_file(self) -> None:
        """main() rejects an agent file no harness references.

        Validation criterion 2 of issue #814.
        """
        harness_path = self.write_based_read_runtime_harness()
        self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Write\n---\nbody\n",
            filename="custom-agent.md",
        )
        self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read\n---\nbody\n",
            filename="test-orphan.md",
        )
        _write_empty_lock(self.root, harness_path)

        stderr = io.StringIO()
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main([])

        self.assertEqual(1, result)
        self.assertIn("test-orphan.md", stderr.getvalue())
        self.assertIn("not referenced by any harness", stderr.getvalue())

    def test_harness_in_subdirectory_discovered_for_agent_privilege(self) -> None:
        """A harness in a subdirectory under harness_root is discovered by rglob."""
        nested_dir = self.harness_dir / "nested"
        nested_dir.mkdir(parents=True)
        path = nested_dir / "nested-harness.yaml"
        path.write_text(
            "role: retro\n"
            "agent: agents/nested-agent.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            encoding="utf-8",
        )
        agent_path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
            filename="nested-agent.md",
        )

        diagnostics = checker.check_agent_frontmatter(
            agent_path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any("mutation tool(s) bash" in d for d in diagnostics),
            f"Expected mutation tool rejection from nested harness, got: {diagnostics}",
        )

    def test_malformed_privilege_levels_surfaces_diagnostic(self) -> None:
        """A harness with malformed privilege_levels surfaces a diagnostic instead of failing open."""
        path = self.harness_dir / "malformed.yaml"
        path.write_text(
            "role: retro\n"
            "agent: agents/malformed-agent.md\n"
            "privilege_levels:\n"
            "  invalid mapping\n",
            encoding="utf-8",
        )
        agent_path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
            filename="malformed-agent.md",
        )

        diagnostics = checker.check_agent_frontmatter(
            agent_path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any("invalid privilege_levels mapping" in d for d in diagnostics),
            f"Expected invalid privilege_levels mapping diagnostic, got: {diagnostics}",
        )

    def test_duplicate_privilege_levels_surfaces_diagnostic(self) -> None:
        """A harness with duplicate privilege_levels surfaces a diagnostic instead of failing open."""
        path = self.harness_dir / "duplicate.yaml"
        path.write_text(
            "role: retro\n"
            "agent: agents/duplicate-agent.md\n"
            "privilege_levels:\n"
            "  runtime: read\n"
            "privilege_levels:\n"
            "  runtime: read\n",
            encoding="utf-8",
        )
        agent_path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
            filename="duplicate-agent.md",
        )

        diagnostics = checker.check_agent_frontmatter(
            agent_path, harness_root=self.harness_dir
        )
        self.assertTrue(
            any("duplicate top-level privilege_levels" in d for d in diagnostics),
            f"Expected duplicate privilege_levels diagnostic, got: {diagnostics}",
        )

    def _get_harness_integrity_pattern(self, config_name: str) -> str:
        """Extract the harness-integrity hook's files: pattern from config_name."""
        config_path = checker.REPO_ROOT / config_name
        content = config_path.read_text(encoding="utf-8")

        match = re.search(
            r"id: harness-integrity\n(?:.*\n)*?\s*files: (?P<pattern>\S+)",
            content,
        )
        self.assertIsNotNone(
            match,
            f"Expected to find the harness-integrity hook in {config_name}",
        )
        assert match is not None
        return match.group("pattern")

    def test_privilege_levels_without_runtime_fails_closed(self) -> None:
        """A harness declaring privilege_levels without runtime fails closed."""
        for name, levels_yaml in (
            ("flow", "privilege_levels: {pre_script: read, post_script: write}\n"),
            (
                "block",
                "privilege_levels:\n  pre_script: read\n  post_script: write\n",
            ),
            (
                "empty-scalar",
                "privilege_levels:\n  runtime:\n",
            ),
            (
                "empty-string",
                "privilege_levels:\n  runtime: ''\n",
            ),
            (
                "boolean-false",
                "privilege_levels:\n  runtime: false\n",
            ),
            (
                "null-literal",
                "privilege_levels:\n  runtime: null\n",
            ),
            (
                "tilde-null",
                "privilege_levels:\n  runtime: ~\n",
            ),
        ):
            with self.subTest(style=name):
                path = self.harness_dir / f"missing-runtime-{name}.yaml"
                path.write_text(
                    "role: retro\n"
                    f"agent: agents/missing-runtime-{name}-agent.md\n"
                    f"{levels_yaml}",
                    encoding="utf-8",
                )
                agent_path = self.write_agent(
                    "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
                    filename=f"missing-runtime-{name}-agent.md",
                )

                diagnostics = checker.check_agent_frontmatter(
                    agent_path, harness_root=self.harness_dir
                )
                self.assertTrue(
                    any(
                        "privilege_levels.runtime cannot be determined" in d
                        for d in diagnostics
                    ),
                    f"Expected runtime cannot be determined diagnostic for {name}, got: {diagnostics}",
                )
                # The mutation tool (Bash) is not permitted: the gate fails
                # closed on the undeterminable runtime, so the agent file
                # with Bash does not pass cleanly.
                self.assertTrue(
                    diagnostics,
                    f"Expected the gate to fail closed for {name}",
                )

    def test_privilege_levels_additional_falsy_scalars_fail_closed(self) -> None:
        """The YAML falsy literals 'no' and 'off' also fail closed (issue #876)."""
        for name, runtime_literal in (("no-literal", "no"), ("off-literal", "off")):
            with self.subTest(style=name):
                path = self.harness_dir / f"falsy-{name}.yaml"
                path.write_text(
                    "role: retro\n"
                    f"agent: agents/falsy-{name}-agent.md\n"
                    "privilege_levels:\n"
                    "  pre_script: read\n"
                    f"  runtime: {runtime_literal}\n"
                    "  post_script: write\n",
                    encoding="utf-8",
                )
                agent_path = self.write_agent(
                    "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
                    filename=f"falsy-{name}-agent.md",
                )

                diagnostics = checker.check_agent_frontmatter(
                    agent_path, harness_root=self.harness_dir
                )
                self.assertTrue(
                    any(
                        "privilege_levels.runtime cannot be determined" in d
                        for d in diagnostics
                    ),
                    f"Expected runtime cannot be determined diagnostic for "
                    f"{runtime_literal!r}, got: {diagnostics}",
                )

    def test_privilege_levels_unrecognized_runtime_rejected(self) -> None:
        """Unrecognized privilege_levels.runtime scalars fail closed (issue #876).

        A runtime value that is truthy, not a YAML falsy/boolean/null
        literal, and not 'read' or 'write' (case-insensitively) must emit
        an explicit invalid-runtime diagnostic rather than silently
        bypassing tool restrictions for an agent declaring mutation tools.
        """
        for runtime_value in ("disabled", "invalid", "raed"):
            with self.subTest(runtime_value=runtime_value):
                path = self.harness_dir / f"unrecognized-{runtime_value}.yaml"
                path.write_text(
                    "role: retro\n"
                    f"agent: agents/unrecognized-{runtime_value}-agent.md\n"
                    "privilege_levels:\n"
                    "  pre_script: read\n"
                    f"  runtime: {runtime_value}\n"
                    "  post_script: write\n",
                    encoding="utf-8",
                )
                agent_path = self.write_agent(
                    "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
                    filename=f"unrecognized-{runtime_value}-agent.md",
                )

                diagnostics = checker.check_agent_frontmatter(
                    agent_path, harness_root=self.harness_dir
                )
                expected = (
                    f"invalid privilege_levels.runtime '{runtime_value}' "
                    "(expected 'read' or 'write')"
                )
                self.assertTrue(
                    any(expected in d for d in diagnostics),
                    f"Expected {expected!r} diagnostic for {runtime_value!r}, "
                    f"got: {diagnostics}",
                )
                self.assertTrue(
                    diagnostics,
                    f"Expected the gate to fail closed for {runtime_value!r}",
                )

    def test_privilege_levels_runtime_case_insensitive_normalization(self) -> None:
        """A recognized runtime value normalizes case-insensitively (issue #876).

        'Read' (and padded/upper-cased variants) resolve to the 'read'
        runtime and still enforce mutation-tool restrictions -- they are
        not silently skipped, and they do not trip the invalid-runtime
        diagnostic since they normalize to a permitted value.
        """
        for idx, runtime_value in enumerate(("Read", " read ", "READ")):
            with self.subTest(runtime_value=runtime_value):
                safe = runtime_value.strip().lower()
                path = (
                    self.harness_dir / f"cased-{idx}-{safe}-{len(runtime_value)}.yaml"
                )
                path.write_text(
                    "role: retro\n"
                    f"agent: agents/cased-{idx}-{safe}-{len(runtime_value)}-agent.md\n"
                    "privilege_levels:\n"
                    "  pre_script: read\n"
                    f"  runtime: {runtime_value!r}\n"
                    "  post_script: write\n",
                    encoding="utf-8",
                )
                agent_path = self.write_agent(
                    "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
                    filename=f"cased-{idx}-{safe}-{len(runtime_value)}-agent.md",
                )

                diagnostics = checker.check_agent_frontmatter(
                    agent_path, harness_root=self.harness_dir
                )
                self.assertTrue(
                    any(
                        "not permitted under privilege_levels.runtime: read" in d
                        for d in diagnostics
                    ),
                    f"Expected a mutation-tool diagnostic for {runtime_value!r}, "
                    f"got: {diagnostics}",
                )
                self.assertFalse(
                    any("invalid privilege_levels.runtime" in d for d in diagnostics),
                    f"Did not expect an invalid-runtime diagnostic for "
                    f"{runtime_value!r}, got: {diagnostics}",
                )

        # 'WRITE' normalizes to the 'write' runtime, which does not
        # restrict tools, so an agent with Bash still passes cleanly.
        path = self.harness_dir / "cased-write.yaml"
        path.write_text(
            "role: retro\n"
            "agent: agents/cased-write-agent.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: WRITE\n"
            "  post_script: write\n",
            encoding="utf-8",
        )
        agent_path = self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
            filename="cased-write-agent.md",
        )
        self.assertEqual(
            [],
            checker.check_agent_frontmatter(agent_path, harness_root=self.harness_dir),
        )

    def test_cli_main_rejects_invalid_runtime_scalar(self) -> None:
        """main() fails closed on an unrecognized privilege_levels.runtime.

        Validation criterion 2 of issue #876.
        """
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        harness_path = self.harness_dir / "custom-agent.yaml"
        harness_path.write_text(
            f'base: "{base}"\n'
            "pre_script: scripts/pre.sh\n"
            "post_script: scripts/post.sh\n"
            "agent: agents/custom-agent.md\n"
            "privilege_levels: {runtime: invalid}\n",
            encoding="utf-8",
        )
        scripts_dir = self.root / ".fullsend" / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "pre.sh").write_text("", encoding="utf-8")
        (scripts_dir / "post.sh").write_text("", encoding="utf-8")
        self.write_agent(
            "---\nname: x\ndescription: y\ntools: Read, Bash\n---\nbody\n",
            filename="custom-agent.md",
        )
        _write_empty_lock(self.root, harness_path)

        stderr = io.StringIO()
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main([])

        self.assertEqual(1, result)
        self.assertIn(
            "invalid privilege_levels.runtime 'invalid' (expected 'read' or 'write')",
            stderr.getvalue(),
        )

    def test_pre_commit_hook_trigger_matches_agent_paths(self) -> None:
        """The harness-integrity hook's files: pattern covers .fullsend/agents/*.md.

        Both the local gate (.pre-commit-config.yaml) and the CI gate
        (.github/pre-commit-ci.yaml) must trigger on agent definition files.
        """
        for config_name in (".pre-commit-config.yaml", ".github/pre-commit-ci.yaml"):
            with self.subTest(config=config_name):
                pattern = self._get_harness_integrity_pattern(config_name)

                for sample in (
                    ".fullsend/agents/protobot-coordinator.md",
                    ".fullsend/agents/another-agent.md",
                ):
                    with self.subTest(sample=sample):
                        self.assertIsNotNone(
                            re.match(pattern, sample),
                            f"Expected {sample!r} to match files: {pattern!r} "
                            f"in {config_name}",
                        )

    def test_pre_commit_hook_trigger_matches_wrapper_scripts(self) -> None:
        """The harness-integrity hook's files: pattern covers wrapper scripts.

        Both the local gate (.pre-commit-config.yaml) and the CI gate
        (.github/pre-commit-ci.yaml) must trigger on
        .fullsend/scripts/pre-coordinator-guard.sh and
        .fullsend/scripts/pre-fix-branch-sync.sh (issue #842).
        """
        for config_name in (".pre-commit-config.yaml", ".github/pre-commit-ci.yaml"):
            with self.subTest(config=config_name):
                pattern = self._get_harness_integrity_pattern(config_name)

                for script in (
                    ".fullsend/scripts/pre-coordinator-guard.sh",
                    ".fullsend/scripts/pre-fix-branch-sync.sh",
                ):
                    with self.subTest(script=script):
                        self.assertIsNotNone(
                            re.match(pattern, script),
                            f"Expected {script!r} to match files: {pattern!r} "
                            f"in {config_name}",
                        )

    def test_get_harness_integrity_pattern_extracts_expected_regex(self) -> None:
        """_get_harness_integrity_pattern extracts valid patterns from both gate configs."""
        sample_agent_path = ".fullsend/agents/protobot-coordinator.md"
        sample_unrelated_path = "docs/overview.md"

        for config_name in (".pre-commit-config.yaml", ".github/pre-commit-ci.yaml"):
            with self.subTest(config=config_name):
                pattern = self._get_harness_integrity_pattern(config_name)
                self.assertIsInstance(pattern, str)
                self.assertTrue(len(pattern) > 0)

                try:
                    compiled = re.compile(pattern)
                except re.error as err:
                    self.fail(f"Invalid regex {pattern!r} in {config_name}: {err}")

                self.assertIsNotNone(
                    compiled.match(sample_agent_path),
                    f"Expected {sample_agent_path!r} to match files: "
                    f"{pattern!r} in {config_name}",
                )
                self.assertIsNone(
                    compiled.match(sample_unrelated_path),
                    f"Expected {sample_unrelated_path!r} not to match files: "
                    f"{pattern!r} in {config_name}",
                )


class HarnessLockCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        """Create an isolated harness directory and lock path for each test."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.harness_dir = self.root / ".fullsend" / "harness"
        self.harness_dir.mkdir(parents=True)
        self.path = self.harness_dir / "code.yaml"
        self.lock_path = self.root / ".fullsend" / "lock.yaml"
        self.base_fetch_url = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/"
            "harness/code.yaml"
        )
        self.base_yaml = (
            "pre_script: scripts/pre-code.sh\npost_script: scripts/post-code.sh\n"
        )
        self.base = (
            self.base_fetch_url
            + "#sha256="
            + hashlib.sha256(self.base_yaml.encode()).hexdigest()
        )
        self.pre_script_url = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/"
            "scripts/pre-code.sh"
        )
        self.post_script_url = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/"
            "scripts/post-code.sh"
        )

    def write_harness(self, content: str) -> Path:
        """Write one harness entry and return its path."""
        self.path.write_text(content, encoding="utf-8")
        return self.path

    def write_lock(self, data: dict) -> None:
        """Write a lock file from a plain dict, matching fullsend's layout."""
        self.lock_path.write_text(checker.yaml.safe_dump(data), encoding="utf-8")

    def fresh_dependency(self, field: str, url: str, sha256: str) -> dict:
        """Return one dependency entry in lock.yaml's on-disk shape."""
        return {"field": field, "url": url, "sha256": sha256, "type": "script"}

    def directory_dependency(self, field: str, url: str, file_sha256: str) -> dict:
        """Return a directory-pinned dependency for the script at url."""
        script_name = url.rsplit("/", maxsplit=1)[-1]
        manifest = {script_name: file_sha256}
        return {
            "field": field,
            "url": url,
            "sha256": checker._compute_tree_hash(manifest),
            "type": "directory",
            "files": [
                {"path": script_name, "sha256": file_sha256},
            ],
        }

    def fresh_lock_data(self) -> dict:
        """Return lock data whose harness hash matches self.path's content."""
        current_hash = hashlib.sha256(self.path.read_bytes()).hexdigest()
        return {
            "version": 1,
            "harnesses": {
                "code": {
                    "source": "harness/code.yaml",
                    "sha256": current_hash,
                    "dependencies": [
                        self.fresh_dependency(
                            "pre_script", self.pre_script_url, "b" * 64
                        ),
                        self.fresh_dependency(
                            "post_script", self.post_script_url, "c" * 64
                        ),
                    ],
                }
            },
        }

    def test_compute_tree_hash_matches_fullsend_vector(self) -> None:
        """Match Fullsend's sorted path:digest format for a nested manifest."""
        files = {
            "nested/b.sh": (
                "3e23e8160039594a33894f6564e1b1348bbd7a0088d42c4acb73eeaed59c009d"  # pragma: allowlist secret
            ),
            "a.sh": (
                "ca978112ca1bbdcafac231b39a23dc4da786eff8147c4e72b9807785afee48bb"  # pragma: allowlist secret
            ),
        }

        self.assertEqual(
            "7a04830f1193a6ad233e4b2c1407f0852ffed57cff25455a11175edd8a46ec86",  # pragma: allowlist secret
            checker._compute_tree_hash(files),
        )

    def test_inherited_script_fields_reports_both_when_unset(self) -> None:
        """Report both scripts inherited when the overlay sets neither."""
        path = self.write_harness(f'base: "{self.base}"\n')

        self.assertEqual(
            ["pre_script", "post_script"], checker.inherited_script_fields(path)
        )

    def test_inherited_script_fields_respects_local_override(self) -> None:
        """Treat a locally set script field as not inherited."""
        path = self.write_harness(
            f'base: "{self.base}"\npre_script: scripts/pre-code-jira.sh\n'
        )

        self.assertEqual(["post_script"], checker.inherited_script_fields(path))

    def test_inherited_script_fields_treats_null_and_empty_as_inherited(
        self,
    ) -> None:
        """Treat null and empty script values as inherited from the base."""
        path = self.write_harness(
            f'base: "{self.base}"\npre_script:\npost_script: ""\n'
        )

        self.assertEqual(
            ["pre_script", "post_script"], checker.inherited_script_fields(path)
        )

    def test_inherited_script_fields_treats_empty_binary_as_inherited(self) -> None:
        """Treat empty YAML binary scalars like empty script values."""
        path = self.write_harness(
            f'base: "{self.base}"\npre_script: !!binary ""\npost_script: !!binary ""\n'
        )

        self.assertEqual(
            ["pre_script", "post_script"], checker.inherited_script_fields(path)
        )

    def test_inherited_script_fields_treats_whitespace_as_override(self) -> None:
        """Match Fullsend: a whitespace-only script is a local override."""
        path = self.write_harness(
            f'base: "{self.base}"\npre_script: " "\npost_script: ""\n'
        )

        self.assertEqual(["post_script"], checker.inherited_script_fields(path))

    def test_inherited_script_fields_fails_closed_on_yaml_error(self) -> None:
        """Require both pins when PyYAML cannot parse a Fullsend scalar."""
        path = self.write_harness(f'base: "{self.base}"\npre_script: !literal ""\n')

        self.assertEqual(
            ["pre_script", "post_script"], checker.inherited_script_fields(path)
        )
        diagnostics = checker.check_harness_lock_coverage(path, None)
        self.assertTrue(any("no .fullsend/lock.yaml" in d for d in diagnostics))

    def test_inherited_script_fields_fails_closed_without_pyyaml(self) -> None:
        """Require both script pins when YAML parsing is unavailable."""
        path = self.write_harness(f'base: "{self.base}"\n')

        with patch.object(checker, "yaml", None):
            self.assertEqual(
                ["pre_script", "post_script"], checker.inherited_script_fields(path)
            )

    def test_inherited_script_fields_fails_closed_on_read_error(self) -> None:
        """Require both pins when the harness cannot be read."""
        path = self.write_harness(f'base: "{self.base}"\n')

        with patch.object(
            checker.Path, "read_text", side_effect=PermissionError("denied")
        ):
            self.assertEqual(
                ["pre_script", "post_script"], checker.inherited_script_fields(path)
            )

    def test_load_lock_file_missing_returns_none(self) -> None:
        """Treat a missing lock file as no lock data, not an error."""
        self.assertIsNone(checker.load_lock_file(self.root))

    def test_load_lock_file_rejects_invalid_yaml(self) -> None:
        """Raise LockFileError for unparseable YAML."""
        self.lock_path.write_text("version: [1\n", encoding="utf-8")

        with self.assertRaises(checker.LockFileError):
            checker.load_lock_file(self.root)

    def test_load_lock_file_requires_pyyaml(self) -> None:
        """Raise LockFileError instead of silently skipping lock parsing."""
        self.write_harness(f'base: "{self.base}"\n')
        self.write_lock(self.fresh_lock_data())

        with (
            patch.object(checker, "yaml", None),
            self.assertRaises(checker.LockFileError) as error,
        ):
            checker.load_lock_file(self.root)

        self.assertIn("PyYAML", str(error.exception))

    def test_load_lock_file_rejects_non_mapping(self) -> None:
        """Raise LockFileError when the top-level document is not a mapping."""
        self.lock_path.write_text("- not\n- a\n- mapping\n", encoding="utf-8")

        with self.assertRaises(checker.LockFileError):
            checker.load_lock_file(self.root)

    def test_load_lock_file_parses_valid_lock(self) -> None:
        """Parse a well-formed lock file into a plain dict."""
        path = self.write_harness(f'base: "{self.base}"\n')
        self.write_lock(self.fresh_lock_data())

        data = checker.load_lock_file(self.root)

        self.assertEqual("harness/code.yaml", data["harnesses"]["code"]["source"])
        self.assertTrue(path.exists())

    def test_load_lock_file_rejects_missing_or_unsupported_version(self) -> None:
        """Refuse lock files fullsend would ignore instead of enforcing."""
        self.write_harness(f'base: "{self.base}"\n')
        for version in (None, True, 2):
            with self.subTest(version=version):
                lock_data = self.fresh_lock_data()
                if version is None:
                    del lock_data["version"]
                else:
                    lock_data["version"] = version
                self.write_lock(lock_data)

                with self.assertRaises(checker.LockFileError):
                    checker.load_lock_file(self.root)

    def _find_precommit_hook(self, config: dict, hook_id: str) -> dict:
        """Return the first hook named *hook_id* in a loaded pre-commit config.

        Guards against a YAML ``repos: null`` or ``hooks: null`` value:
        ``yaml.safe_load`` maps either to ``None`` rather than an empty
        collection, so indexing or ``.get``-ing it directly and
        iterating the result raises ``TypeError: 'NoneType' object is
        not iterable`` instead of letting ``next()`` report no match
        (issue #1185, sibling to the guard applied for issue #998 in
        ``scripts/lint.py``'s ``_as_list`` and
        ``scripts/test_check_agents_governance.py``'s
        ``_get_agents_governance_hook``). A non-mapping ``repos``/``hooks``
        element is likewise skipped instead of crashing on ``.get``.
        """
        return next(
            hook
            for repo in config.get("repos") or []
            if isinstance(repo, dict)
            for hook in repo.get("hooks") or []
            if isinstance(hook, dict) and hook.get("id") == hook_id
        )

    def test_lock_file_is_excluded_from_secret_scan(self) -> None:
        """A tool-generated lock without secret pragmas must pass the gate."""
        config = checker.yaml.safe_load(
            (checker.REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        )
        detect_secrets = self._find_precommit_hook(config, "detect-secrets")

        self.assertIsNotNone(
            re.search(detect_secrets["exclude"], ".fullsend/lock.yaml")
        )

    def test_lock_file_is_excluded_from_yamllint(self) -> None:
        """A tool-generated lock without a document start must pass the gate."""
        config = checker.yaml.safe_load(
            (checker.REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
        )
        yamllint = self._find_precommit_hook(config, "yamllint")

        self.assertIsNotNone(re.search(yamllint["exclude"], ".fullsend/lock.yaml"))

    def test_find_precommit_hook_handles_null_repos_and_hooks(self) -> None:
        """A null ``repos``/``hooks`` value must not raise ``TypeError``.

        ``yaml.safe_load`` maps an explicit or implicit null value
        (``repos: null``, ``hooks: ~``, or a key with no value) to
        ``None``, so iterating it directly used to raise ``TypeError:
        'NoneType' object is not iterable``. With the guard in place,
        a lookup that finds no match raises ``StopIteration`` instead,
        same as the pre-existing "hook not found" behavior.
        """
        malformed_configs = [
            {"repos": None},
            {"repos": [{"repo": "local", "hooks": None}]},
            {"repos": [None]},
        ]
        for config in malformed_configs:
            with (
                self.subTest(config=config),
                self.assertRaises(StopIteration),
            ):
                self._find_precommit_hook(config, "any-hook")

    def test_coverage_requires_lock_when_local_scripts_override_base(self) -> None:
        """Do not skip a base-composing harness when local scripts are set."""
        path = self.write_harness(
            f'base: "{self.base}"\n'
            "pre_script: scripts/pre-code-jira.sh\n"
            "post_script: scripts/post-code-jira.sh\n"
        )

        diagnostics = checker.check_harness_lock_coverage(path, None)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("no .fullsend/lock.yaml", diagnostics[0])

    def test_coverage_detects_stale_hash_with_local_scripts(self) -> None:
        """Require a fresh lock even when local scripts replace the base ones."""
        path = self.write_harness(
            f'base: "{self.base}"\n'
            "pre_script: scripts/pre-code-jira.sh\n"
            "post_script: scripts/post-code-jira.sh\n"
        )
        lock_data = self.fresh_lock_data()
        lock_data["harnesses"]["code"]["sha256"] = "0" * 64

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("is stale", diagnostics[0])

    def test_coverage_skips_base_less_standalone_harness(self) -> None:
        """Do not require lock coverage for an approved standalone harness."""
        path = self.harness_dir / "protobot-coordinator.yaml"
        path.write_text(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            encoding="utf-8",
        )

        self.assertEqual(
            ["pre_script", "post_script"], checker.inherited_script_fields(path)
        )
        self.assertEqual(
            [],
            checker.check_harness_lock_coverage(
                path, None, harness_root=self.harness_dir
            ),
        )

    def test_online_skips_base_less_standalone_harness(self) -> None:
        """Never fetch inherited scripts for a base-less standalone harness."""
        path = self.harness_dir / "protobot-coordinator.yaml"
        path.write_text(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n",
            encoding="utf-8",
        )
        lock_data = {
            "version": 1,
            "harnesses": {
                "protobot-coordinator": {
                    "dependencies": [
                        self.fresh_dependency(
                            "pre_script", self.pre_script_url, "b" * 64
                        ),
                        self.fresh_dependency(
                            "post_script", self.post_script_url, "c" * 64
                        ),
                    ]
                }
            },
        }

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            diagnostics = checker.check_harness_lock_online(
                path, lock_data, harness_root=self.harness_dir
            )

        self.assertEqual([], diagnostics)
        build_opener.assert_not_called()

    def test_coverage_requires_lock_file(self) -> None:
        """Report a missing lock file when a script is inherited."""
        path = self.write_harness(f'base: "{self.base}"\n')

        diagnostics = checker.check_harness_lock_coverage(path, None)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("no .fullsend/lock.yaml", diagnostics[0])
        self.assertIn("fullsend lock code", diagnostics[0])

    def test_lock_online_does_not_skip_missing_lock(self) -> None:
        """Fail closed when online validation is called without a lock file."""
        path = self.write_harness(
            f'base: "{self.base}"\n'
            "pre_script: scripts/pre-code-jira.sh\n"
            "post_script: scripts/post-code-jira.sh\n"
        )

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            diagnostics = checker.check_harness_lock_online(path, None)

        self.assertTrue(any("no .fullsend/lock.yaml" in d for d in diagnostics))
        build_opener.assert_not_called()

    def test_coverage_requires_harness_entry(self) -> None:
        """Report a missing harness entry in an otherwise valid lock file."""
        path = self.write_harness(f'base: "{self.base}"\n')

        diagnostics = checker.check_harness_lock_coverage(path, {"harnesses": {}})

        self.assertEqual(1, len(diagnostics))
        self.assertIn("has no entry for harness 'code'", diagnostics[0])

    def test_coverage_accepts_safe_url_without_guessing_path_offline(self) -> None:
        """Offline, accept a safe base-version URL and leave path checks online."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        lock_data["harnesses"]["code"]["dependencies"][0]["url"] = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/"
            "scripts/pre-fix.sh"
        )

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertEqual([], diagnostics)

    def test_coverage_detects_stale_harness_hash(self) -> None:
        """Report a stale lock entry when the harness content has changed."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        lock_data["harnesses"]["code"]["sha256"] = "0" * 64

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("is stale", diagnostics[0])
        self.assertIn("fullsend lock --update code", diagnostics[0])

    def test_coverage_requires_dependency_entry(self) -> None:
        """Report a missing inherited dependency pin."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        lock_data["harnesses"]["code"]["dependencies"] = [
            self.fresh_dependency("pre_script", self.pre_script_url, "b" * 64)
        ]

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("does not pin inherited post_script", diagnostics[0])

    def test_coverage_detects_invalid_sha256(self) -> None:
        """Report a malformed sha256 on a pinned dependency."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        lock_data["harnesses"]["code"]["dependencies"][0]["sha256"] = "not-a-hash"

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertTrue(
            any("invalid sha256" in diagnostic for diagnostic in diagnostics)
        )

    def test_coverage_detects_version_drift(self) -> None:
        """Report a dependency pinned to a different agents version."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        lock_data["harnesses"]["code"]["dependencies"][0]["url"] = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v9.9.9/"
            "scripts/pre-code.sh"
        )

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertTrue(
            any("outside the base version" in diagnostic for diagnostic in diagnostics)
        )

    def test_coverage_passes_for_fresh_complete_entry(self) -> None:
        """Accept a fresh lock entry that pins every inherited script."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()

        self.assertEqual([], checker.check_harness_lock_coverage(path, lock_data))

    def test_coverage_accepts_directory_pin_with_file_manifest(self) -> None:
        """Accept Fullsend's directory pin shape with a per-file manifest."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        lock_data["harnesses"]["code"]["dependencies"] = [
            self.directory_dependency("pre_script", self.pre_script_url, "b" * 64),
            self.directory_dependency("post_script", self.post_script_url, "c" * 64),
        ]

        self.assertEqual([], checker.check_harness_lock_coverage(path, lock_data))

    def test_coverage_rejects_directory_tree_hash_mismatch(self) -> None:
        """Report a directory pin whose tree hash disagrees with its manifest."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        dependency = self.directory_dependency(
            "pre_script", self.pre_script_url, "b" * 64
        )
        dependency["sha256"] = "0" * 64
        lock_data["harnesses"]["code"]["dependencies"][0] = dependency

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertTrue(
            any("directory tree SHA-256 mismatch" in d for d in diagnostics)
        )

    def test_coverage_rejects_empty_directory_manifest(self) -> None:
        """Reject a directory pin without a files manifest."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        dependency = self.directory_dependency(
            "pre_script", self.pre_script_url, "b" * 64
        )
        dependency["files"] = []
        lock_data["harnesses"]["code"]["dependencies"][0] = dependency

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertTrue(any("non-empty files manifest" in d for d in diagnostics))

    def test_coverage_rejects_non_mapping_directory_file(self) -> None:
        """Reject a directory manifest entry that is not a mapping."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        dependency = self.directory_dependency(
            "pre_script", self.pre_script_url, "b" * 64
        )
        dependency["files"] = [["not-a-mapping"]]
        lock_data["harnesses"]["code"]["dependencies"][0] = dependency

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertTrue(any("files[0] must be a mapping" in d for d in diagnostics))

    def test_coverage_rejects_unsafe_directory_file_path(self) -> None:
        """Reject a directory manifest path that escapes its directory."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        dependency = self.directory_dependency(
            "pre_script", self.pre_script_url, "b" * 64
        )
        dependency["files"] = [{"path": "../pre-code.sh", "sha256": "b" * 64}]
        lock_data["harnesses"]["code"]["dependencies"][0] = dependency

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertTrue(any("has an unsafe path" in d for d in diagnostics))

    def test_online_rejects_unsafe_directory_file_path_before_fetch(self) -> None:
        """Validate manifest paths before constructing an online fetch URL."""
        dependency = self.directory_dependency(
            "pre_script", self.pre_script_url, "b" * 64
        )
        dependency["files"] = [{"path": "../pre-code.sh", "sha256": "b" * 64}]

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            diagnostics = checker._verify_directory_manifest(
                dependency, self.pre_script_url
            )

        self.assertTrue(any("has an unsafe path" in d for d in diagnostics))
        build_opener.assert_not_called()

    def test_coverage_rejects_duplicate_directory_file_path(self) -> None:
        """Reject duplicate paths in a directory manifest."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        dependency = self.directory_dependency(
            "pre_script", self.pre_script_url, "b" * 64
        )
        dependency["files"].append(dict(dependency["files"][0]))
        lock_data["harnesses"]["code"]["dependencies"][0] = dependency

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertTrue(any("duplicates path" in d for d in diagnostics))

    def test_coverage_rejects_duplicate_dependency_field(self) -> None:
        """Report duplicate lock dependencies for the same script field."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        dependencies = lock_data["harnesses"]["code"]["dependencies"]
        dependencies.append(dict(dependencies[0]))

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertTrue(any("is pinned more than once" in d for d in diagnostics))

    def test_coverage_accepts_nested_base_path(self) -> None:
        """Accept a nested base whose scripts retain its scaffold prefix."""
        nested_root = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/nested/dir/"
        )
        nested_base = nested_root + "harness/code.yaml#sha256=" + "a" * 64
        path = self.write_harness(f'base: "{nested_base}"\n')
        lock_data = self.fresh_lock_data()
        lock_data["harnesses"]["code"]["dependencies"][0]["url"] = (
            nested_root + "scripts/pre-code.sh"
        )
        lock_data["harnesses"]["code"]["dependencies"][1]["url"] = (
            nested_root + "scripts/post-code.sh"
        )

        self.assertEqual([], checker.check_harness_lock_coverage(path, lock_data))

    def test_coverage_accepts_root_script_for_nested_base_offline(self) -> None:
        """Offline, defer nested scaffold-path checks to the online base read."""
        nested_base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/"
            "nested/dir/harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(f'base: "{nested_base}"\n')
        lock_data = self.fresh_lock_data()

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertEqual([], diagnostics)

    def test_coverage_does_not_call_an_unparseable_lock_absent(self) -> None:
        """Distinguish an unparseable lock from a missing lock file."""
        path = self.write_harness(f'base: "{self.base}"\n')

        diagnostics = checker.check_harness_lock_coverage(
            path,
            None,
            lock_error=".fullsend/lock.yaml is not valid YAML: boom",
        )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("cannot be used", diagnostics[0])
        self.assertNotIn("with no .fullsend/lock.yaml", diagnostics[0])

    def test_coverage_suppresses_lock_advice_when_base_is_invalid(self) -> None:
        """Let the base error stand alone instead of advising a bogus re-pin."""
        path = self.write_harness('base: "https://invalid"\n')

        self.assertEqual([], checker.check_harness_lock_coverage(path, None))

    def test_tree_hash_matches_fixed_two_file_vector(self) -> None:
        """Pin Fullsend's sorted ``path:sha256`` tree-hash format."""
        files = {"a.sh": "b" * 64, "lib/c.sh": "d" * 64}

        self.assertEqual(
            "c3d0cf20577a0a65f5df14ce86b6197bace382bad863d580237bcacf06c03ecf",  # pragma: allowlist secret
            checker._compute_tree_hash(files),
        )

    def test_coverage_handles_non_string_dependency_field(self) -> None:
        """Report a missing pin instead of crashing on an unhashable field."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        lock_data["harnesses"]["code"]["dependencies"][0]["field"] = ["pre_script"]

        diagnostics = checker.check_harness_lock_coverage(path, lock_data)

        self.assertTrue(
            any(
                "does not pin inherited pre_script" in diagnostic
                for diagnostic in diagnostics
            )
        )

    def test_online_handles_non_string_dependency_field(self) -> None:
        """Report inherited fields missing from a malformed online lock index."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        for dependency in lock_data["harnesses"]["code"]["dependencies"]:
            dependency["field"] = ["pre_script"]

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = _TestResponse(
                self.base_yaml.encode(), self.base_fetch_url
            )
            diagnostics = checker.check_harness_lock_online(path, lock_data)

        self.assertEqual(2, len(diagnostics))
        self.assertTrue(all("does not pin inherited" in d for d in diagnostics))

    def test_coverage_rejects_unsafe_or_non_agents_dependency_url(self) -> None:
        """Reject URLs outside fullsend-ai/agents or with unsafe paths."""
        path = self.write_harness(f'base: "{self.base}"\n')
        invalid_urls = (
            "https://evil.com/scripts/pre-code.sh",
            "http://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/scripts/pre-code.sh",
            "https://raw.githubusercontent.com/other-org/agents/v0.58.0/scripts/pre-code.sh",
            "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/../pre-code.sh",
        )
        for url in invalid_urls:
            with self.subTest(url=url):
                lock_data = self.fresh_lock_data()
                lock_data["harnesses"]["code"]["dependencies"][0]["url"] = url
                diagnostics = checker.check_harness_lock_coverage(path, lock_data)
                self.assertTrue(
                    any(
                        "has no pinned HTTPS URL" in diagnostic
                        for diagnostic in diagnostics
                    )
                )

    def test_lock_online_uses_base_declared_script_path(self) -> None:
        """Compare lock URLs to the path the pinned base declares, not a guess."""
        base_yaml = (
            "pre_script: scripts/custom-pre.sh\npost_script: scripts/post-code.sh\n"
        )
        base = (
            self.base_fetch_url
            + "#sha256="
            + hashlib.sha256(base_yaml.encode()).hexdigest()
        )
        path = self.write_harness(f'base: "{base}"\n')
        lock_data = self.fresh_lock_data()
        post_bytes = b"post content"
        lock_data["harnesses"]["code"]["dependencies"][1]["sha256"] = hashlib.sha256(
            post_bytes
        ).hexdigest()
        responses = {
            self.base_fetch_url: _TestResponse(base_yaml.encode(), self.base_fetch_url),
            self.post_script_url: _TestResponse(post_bytes, self.post_script_url),
        }

        def fake_open(url, timeout=None):
            return responses[url]

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.side_effect = fake_open
            diagnostics = checker.check_harness_lock_online(path, lock_data)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("pins 'scripts/pre-code.sh'", diagnostics[0])
        self.assertIn(
            "inherited base script is 'scripts/custom-pre.sh'", diagnostics[0]
        )

    def test_lock_online_requires_validation_and_overlay_pins(self) -> None:
        """Cover validation-loop and matching-overlay scripts from the base."""
        base_yaml = (
            "pre_script: scripts/pre-code.sh\n"
            "post_script: scripts/post-code.sh\n"
            "validation_loop:\n"
            "  script: scripts/validate-code-output.sh\n"
            "overlays:\n"
            "  - when: 'event.source.system == \"jira\"'\n"
            "    pre_script: scripts/pre-code-jira.sh\n"
        )
        base = (
            self.base_fetch_url
            + "#sha256="
            + hashlib.sha256(base_yaml.encode()).hexdigest()
        )
        path = self.write_harness(f'base: "{base}"\n')
        lock_data = self.fresh_lock_data()
        pre_bytes, post_bytes = b"pre", b"post"
        lock_data["harnesses"]["code"]["dependencies"][0]["sha256"] = hashlib.sha256(
            pre_bytes
        ).hexdigest()
        lock_data["harnesses"]["code"]["dependencies"][1]["sha256"] = hashlib.sha256(
            post_bytes
        ).hexdigest()
        responses = {
            self.base_fetch_url: base_yaml.encode(),
            self.pre_script_url: pre_bytes,
            self.post_script_url: post_bytes,
        }

        def fake_open(url, timeout=None):
            return _TestResponse(responses[url], url)

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.side_effect = fake_open
            diagnostics = checker.check_harness_lock_online(path, lock_data)

        self.assertEqual(2, len(diagnostics))
        self.assertTrue(
            any("validation_loop.script" in diagnostic for diagnostic in diagnostics)
        )
        self.assertTrue(
            any("overlays[0].pre_script" in diagnostic for diagnostic in diagnostics)
        )

    def test_lock_online_verifies_every_directory_manifest_file(self) -> None:
        """Fetch all directory-pin files, not only the inherited script."""
        path = self.write_harness(f'base: "{self.base}"\n')
        pre_bytes, helper_bytes, post_bytes = b"pre", b"helper", b"post"
        pre_script_name = self.pre_script_url.rsplit("/", maxsplit=1)[-1]
        manifest = {
            pre_script_name: hashlib.sha256(pre_bytes).hexdigest(),
            "lib/helper.sh": hashlib.sha256(helper_bytes).hexdigest(),
        }
        lock_data = self.fresh_lock_data()
        lock_data["harnesses"]["code"]["dependencies"] = [
            {
                "field": "pre_script",
                "url": self.pre_script_url,
                "sha256": checker._compute_tree_hash(manifest),
                "type": "directory",
                "files": [
                    {"path": file_path, "sha256": file_sha256}
                    for file_path, file_sha256 in manifest.items()
                ],
            },
            self.fresh_dependency(
                "post_script",
                self.post_script_url,
                hashlib.sha256(post_bytes).hexdigest(),
            ),
        ]
        helper_url = self.pre_script_url.rsplit("/", maxsplit=1)[0] + "/lib/helper.sh"
        responses = {
            self.base_fetch_url: _TestResponse(
                self.base_yaml.encode(), self.base_fetch_url
            ),
            self.pre_script_url: _TestResponse(pre_bytes, self.pre_script_url),
            helper_url: _TestResponse(b"wrong", helper_url),
            self.post_script_url: _TestResponse(post_bytes, self.post_script_url),
        }

        def fake_open(url, timeout=None):
            return responses[url]

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.side_effect = fake_open
            diagnostics = checker.check_harness_lock_online(path, lock_data)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("SHA-256 mismatch", diagnostics[0])

    def test_lock_online_reports_hash_mismatch(self) -> None:
        """Fetch each inherited script and report a mismatch against its pin."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        responses = {
            self.base_fetch_url: _TestResponse(
                self.base_yaml.encode(), self.base_fetch_url
            ),
            self.pre_script_url: _TestResponse(b"actual", self.pre_script_url),
            self.post_script_url: _TestResponse(b"actual", self.post_script_url),
        }

        def fake_open(url, timeout=None):
            return responses[url]

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.side_effect = fake_open
            diagnostics = checker.check_harness_lock_online(path, lock_data)

        self.assertEqual(2, len(diagnostics))
        self.assertTrue(all("SHA-256 mismatch" in d for d in diagnostics))

    def test_lock_online_passes_when_hashes_match(self) -> None:
        """Accept matching bytes for every inherited, locked script."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        pre_bytes, post_bytes = b"pre content", b"post content"
        lock_data["harnesses"]["code"]["dependencies"][0]["sha256"] = hashlib.sha256(
            pre_bytes
        ).hexdigest()
        lock_data["harnesses"]["code"]["dependencies"][1]["sha256"] = hashlib.sha256(
            post_bytes
        ).hexdigest()
        responses = {
            self.base_fetch_url: _TestResponse(
                self.base_yaml.encode(), self.base_fetch_url
            ),
            self.pre_script_url: _TestResponse(pre_bytes, self.pre_script_url),
            self.post_script_url: _TestResponse(post_bytes, self.post_script_url),
        }

        def fake_open(url, timeout=None):
            return responses[url]

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.side_effect = fake_open
            diagnostics = checker.check_harness_lock_online(path, lock_data)

        self.assertEqual([], diagnostics)

    def test_lock_online_uses_directory_manifest_file_hash(self) -> None:
        """Compare the script bytes to its manifest hash for a directory pin."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        pre_bytes, post_bytes = b"pre content", b"post content"
        lock_data["harnesses"]["code"]["dependencies"] = [
            self.directory_dependency(
                "pre_script",
                self.pre_script_url,
                hashlib.sha256(pre_bytes).hexdigest(),
            ),
            self.directory_dependency(
                "post_script",
                self.post_script_url,
                hashlib.sha256(post_bytes).hexdigest(),
            ),
        ]
        responses = {
            self.base_fetch_url: _TestResponse(
                self.base_yaml.encode(), self.base_fetch_url
            ),
            self.pre_script_url: _TestResponse(pre_bytes, self.pre_script_url),
            self.post_script_url: _TestResponse(post_bytes, self.post_script_url),
        }

        def fake_open(url, timeout=None):
            return responses[url]

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.side_effect = fake_open
            diagnostics = checker.check_harness_lock_online(path, lock_data)

        self.assertEqual([], diagnostics)

    def test_lock_online_skips_when_no_inherited_fields(self) -> None:
        """Skip script fetches when no base script field is inherited."""
        path = self.write_harness(
            f'base: "{self.base}"\n'
            "pre_script: scripts/pre-code-jira.sh\n"
            "post_script: scripts/post-code-jira.sh\n"
        )

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = _TestResponse(
                self.base_yaml.encode(), self.base_fetch_url
            )
            diagnostics = checker.check_harness_lock_online(
                path, self.fresh_lock_data()
            )

        self.assertEqual([], diagnostics)
        build_opener.assert_called_once()

    def test_lock_online_uses_coverage_snapshot(self) -> None:
        """Do not reread inherited fields after coverage validation."""
        path = self.write_harness(f'base: "{self.base}"\n')
        lock_data = self.fresh_lock_data()
        responses = {
            self.base_fetch_url: _TestResponse(
                self.base_yaml.encode(), self.base_fetch_url
            ),
            self.post_script_url: _TestResponse(b"post", self.post_script_url),
        }

        with patch.object(
            checker, "inherited_script_fields", return_value=["post_script"]
        ) as inherited:
            coverage = checker._check_harness_lock_coverage(path, lock_data)
            with patch.object(checker.urllib.request, "build_opener") as build_opener:
                build_opener.return_value.open.side_effect = lambda url, timeout=None: (
                    responses[url]
                )
                checker.check_harness_lock_online(path, lock_data, coverage=coverage)

        self.assertEqual(1, inherited.call_count)

    def test_lock_online_requires_base_overlay_pin_despite_local_overlay(self) -> None:
        """Keep a base overlay pin when a local overlay uses the same index."""
        base_yaml = (
            "overlays:\n"
            '  - when: event == "base-0"\n'
            '  - when: event == "base-1"\n'
            '  - when: event == "base-2"\n'
            "    pre_script: scripts/pre-overlay.sh\n"
        )
        base = (
            self.base_fetch_url
            + "#sha256="
            + hashlib.sha256(base_yaml.encode()).hexdigest()
        )
        path = self.write_harness(
            f'base: "{base}"\n'
            "overlays:\n"
            '  - when: event == "local-0"\n'
            '  - when: event == "local-1"\n'
            '  - when: event == "local-2"\n'
            "    pre_script: scripts/local-overlay.sh\n"
        )

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = _TestResponse(
                base_yaml.encode(), self.base_fetch_url
            )
            diagnostics = checker.check_harness_lock_online(
                path, self.fresh_lock_data()
            )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("overlays[2].pre_script", diagnostics[0])
        build_opener.assert_called_once()

    def test_lock_online_requires_base_forge_pin_despite_local_forge(self) -> None:
        """Keep a base forge pin when the local forge sets the same script field."""
        base_yaml = "forge:\n  github:\n    pre_script: scripts/pre-forge.sh\n"
        base = (
            self.base_fetch_url
            + "#sha256="
            + hashlib.sha256(base_yaml.encode()).hexdigest()
        )
        path = self.write_harness(
            f'base: "{base}"\n'
            "forge:\n"
            "  github:\n"
            "    pre_script: scripts/local-forge.sh\n"
        )

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            build_opener.return_value.open.return_value = _TestResponse(
                base_yaml.encode(), self.base_fetch_url
            )
            diagnostics = checker.check_harness_lock_online(
                path, self.fresh_lock_data()
            )

        self.assertEqual(1, len(diagnostics))
        self.assertIn("forge.github.pre_script", diagnostics[0])
        build_opener.assert_called_once()

    def test_lock_online_skips_when_pinned_base_invalid(self) -> None:
        """Skip online fetches when the harness base entry is invalid."""
        path = self.write_harness('base: "https://invalid"\n')
        lock_data = self.fresh_lock_data()

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            diagnostics = checker.check_harness_lock_online(path, lock_data)

        self.assertEqual([], diagnostics)
        build_opener.assert_not_called()

    def test_check_harness_files_skips_lock_online_when_harness_invalid(self) -> None:
        """Skip lock online fetches when harness has base diagnostics."""
        path = self.write_harness('base: "https://invalid"\n')
        lock_data = self.fresh_lock_data()

        with patch.object(checker.urllib.request, "build_opener") as build_opener:
            diagnostics = checker.check_harness_files(
                [path], online=True, lock_data=lock_data
            )

        self.assertTrue(any("base must be an HTTPS" in d for d in diagnostics))
        build_opener.assert_not_called()

    def test_cli_fails_when_lock_entry_missing(self) -> None:
        """Fail the CLI when an inherited script has no lock coverage."""
        self.write_harness(f'base: "{self.base}"\n')
        stdout = io.StringIO()
        stderr = io.StringIO()

        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(os.environ, {"CI": "false"}),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main([])

        self.assertEqual(1, result)
        self.assertIn("fullsend lock code", stderr.getvalue())

    def test_cli_passes_with_fresh_lock_file(self) -> None:
        """Pass the CLI offline when the lock file fully covers the harness."""
        self.write_harness(f'base: "{self.base}"\n')
        self.write_lock(self.fresh_lock_data())
        stdout = io.StringIO()

        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(os.environ, {"CI": "false"}),
            contextlib.redirect_stdout(stdout),
        ):
            result = checker.main([])

        self.assertEqual(0, result)
        self.assertIn("Validated 1 harness file(s)", stdout.getvalue())

    def test_cli_reports_lock_parse_error_once(self) -> None:
        """Surface a malformed lock file as a single top-level diagnostic."""
        self.write_harness(f'base: "{self.base}"\n')
        self.lock_path.write_text("version: [1\n", encoding="utf-8")
        stderr = io.StringIO()

        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.dict(os.environ, {"CI": "false"}),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main([])

        self.assertEqual(1, result)
        self.assertEqual(1, stderr.getvalue().count("is not valid YAML"))


class ReviewProtectedPathsIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        """Create an isolated repo root with a synthetic taxonomy.go."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.harness_dir = self.root / ".fullsend" / "harness"
        self.harness_dir.mkdir(parents=True)
        self.path = self.harness_dir / "review.yaml"
        self.taxonomy_path = (
            self.root / "validator" / "internal" / "taxonomy" / "taxonomy.go"
        )

    def write_harness(self, content: str, filename: str = "review.yaml") -> Path:
        """Write one harness entry and return its path."""
        target_path = self.harness_dir / filename
        target_path.write_text(content, encoding="utf-8")
        return target_path

    def write_taxonomy(self) -> None:
        """Write a small, deterministic taxonomy.go fixture."""
        self.taxonomy_path.parent.mkdir(parents=True, exist_ok=True)
        self.taxonomy_path.write_text(
            "package taxonomy\n\n"
            "var specificationExact = map[string]bool{\n"
            '\t"Vision.md":       true,\n'
            '\t"Architecture.md": true,\n'
            "}\n\n"
            'var specificationPrefixes = []string{"spec/"}\n\n'
            "var processExact = map[string]bool{\n"
            '\t"AGENTS.md": true,\n'
            "}\n\n"
            "var processPrefixes = []string{\n"
            '\t"docs/",\n'
            '\t".fullsend/",\n'
            "}\n",
            encoding="utf-8",
        )

    # The taxonomy fixture above contributes Vision.md, Architecture.md,
    # spec/, AGENTS.md, docs/, and .fullsend/; checker.py additionally
    # requires .cursor/, .pi/, .codex/, CODEOWNERS, .gitattributes, and
    # .pre-commit-config.yaml (ADDITIONAL_REQUIRED_PROTECTED_PATHS), which
    # taxonomy.go does not yet classify.
    COMPLETE_PATHS = (
        "Vision.md,Architecture.md,spec/,AGENTS.md,docs/,.fullsend/,"
        ".cursor/,.pi/,.codex/,CODEOWNERS,.gitattributes,"
        ".pre-commit-config.yaml"
    )

    def test_review_yaml_with_complete_taxonomy_passes(self) -> None:
        """A path list covering every required taxonomy prefix passes."""
        self.write_taxonomy()
        path = self.write_harness(
            f'env:\n  sandbox:\n    REVIEW_PROTECTED_PATHS: "{self.COMPLETE_PATHS}"\n'
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual([], diagnostics)

    def test_review_yaml_missing_required_taxonomy_path_fails(self) -> None:
        """Omitting a required taxonomy path (e.g. docs/) fails with its name."""
        self.write_taxonomy()
        missing_paths = self.COMPLETE_PATHS.replace("docs/,", "")
        path = self.write_harness(
            f'env:\n  sandbox:\n    REVIEW_PROTECTED_PATHS: "{missing_paths}"\n'
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("missing required taxonomy path", diagnostics[0])
        self.assertIn("docs/", diagnostics[0])

    def test_review_yaml_with_disallowed_implementation_path_fails(self) -> None:
        """Including an Implementation-class directory fails with its name."""
        self.write_taxonomy()
        path = self.write_harness(
            "env:\n  sandbox:\n    REVIEW_PROTECTED_PATHS: "
            f'"{self.COMPLETE_PATHS},scripts/"\n'
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("must not include Implementation-class path", diagnostics[0])
        self.assertIn("scripts/", diagnostics[0])

    def test_review_yaml_malformed_or_empty_protected_paths_fails(self) -> None:
        """An empty or unquoted REVIEW_PROTECTED_PATHS value fails."""
        self.write_taxonomy()

        empty_path = self.write_harness(
            'env:\n  sandbox:\n    REVIEW_PROTECTED_PATHS: ""\n'
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(empty_path)
        self.assertEqual(1, len(diagnostics))
        self.assertIn("must not be empty", diagnostics[0])

        unquoted_path = self.write_harness(
            "env:\n  sandbox:\n    REVIEW_PROTECTED_PATHS: docs/,spec/\n"
        )
        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.parse_review_protected_paths_entries(
                unquoted_path.read_text(encoding="utf-8")
            )
        self.assertIn("must be double-quoted", str(error.exception))

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(unquoted_path)
        self.assertEqual(1, len(diagnostics))
        self.assertIn("must be double-quoted", diagnostics[0])

        with patch.object(checker, "REPO_ROOT", self.root):
            file_diagnostics = checker.check_harness_file(unquoted_path)
        self.assertTrue(
            any("must be double-quoted" in diag for diag in file_diagnostics)
        )

    def test_anchor_and_alias_entries_both_validated(self) -> None:
        """Validate every entry, resolving a YAML alias to its anchor value."""
        self.write_taxonomy()
        missing_paths = self.COMPLETE_PATHS.replace("docs/,", "")
        path = self.write_harness(
            "env:\n"
            "  sandbox:\n"
            "    REVIEW_PROTECTED_PATHS: &review_protected_paths "
            f'"{missing_paths}"  # yamllint disable-line rule:line-length\n'
            "  runner:\n"
            "    REVIEW_PROTECTED_PATHS: *review_protected_paths\n"
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(2, len(diagnostics))
        for diagnostic in diagnostics:
            self.assertIn("docs/", diagnostic)

    def test_undefined_alias_is_rejected(self) -> None:
        """Reject an alias with no prior anchor definition."""
        self.write_taxonomy()
        path = self.write_harness(
            "env:\n  sandbox:\n    REVIEW_PROTECTED_PATHS: *never_defined\n"
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("undefined anchor", diagnostics[0])

    def test_no_review_protected_paths_key_skips_taxonomy_entirely(self) -> None:
        """A harness file without the key never reads taxonomy.go."""
        # Deliberately no write_taxonomy() call: taxonomy.go does not exist.
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(
            f'base: "{base}"\n',
            filename="code.yaml",
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual([], diagnostics)

    def test_review_yaml_missing_protected_paths_key_fails(self) -> None:
        """A review harness file without REVIEW_PROTECTED_PATHS fails."""
        # Deliberately no write_taxonomy() call: fails without needing taxonomy.go.
        path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/v0.58.0/harness/review.yaml#sha256=b158867d03fd8f35f40f6fcd9ff75405abc8c0d5cf72f0cc8a0900f5d58439ea"\n'
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("missing required REVIEW_PROTECTED_PATHS", diagnostics[0])

        with patch.object(checker, "REPO_ROOT", self.root):
            file_diagnostics = checker.check_harness_file(path)

        self.assertEqual(1, len(file_diagnostics))
        self.assertIn("missing required REVIEW_PROTECTED_PATHS", file_diagnostics[0])

    def test_missing_taxonomy_file_reports_diagnostic(self) -> None:
        """Report a diagnostic when taxonomy.go cannot be read."""
        # Deliberately no write_taxonomy() call.
        path = self.write_harness(
            f'env:\n  sandbox:\n    REVIEW_PROTECTED_PATHS: "{self.COMPLETE_PATHS}"\n'
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("taxonomy.go", diagnostics[0])

    def test_non_utf8_taxonomy_file_reports_diagnostic(self) -> None:
        """Fail closed with a clean diagnostic on invalid UTF-8 (issue #855).

        ``UnicodeDecodeError`` is a ``ValueError`` subclass, not an
        ``OSError`` subclass; a bare ``except OSError`` around
        ``read_text(encoding="utf-8")`` lets a non-UTF-8 taxonomy.go
        crash with an unhandled traceback instead of raising
        ``HarnessIntegrityError``.
        """
        self.taxonomy_path.parent.mkdir(parents=True, exist_ok=True)
        self.taxonomy_path.write_bytes(b"\xff\xfe\x00\x00")

        with (
            patch.object(checker, "REPO_ROOT", self.root),
            self.assertRaises(checker.HarnessIntegrityError) as error,
        ):
            checker.load_taxonomy_protected_paths()

        self.assertIn(str(checker.TAXONOMY_RELATIVE_PATH), str(error.exception))
        self.assertIn("UnicodeDecodeError", str(error.exception))

    def test_check_review_protected_paths_attributes_malformed_taxonomy_to_taxonomy_file(
        self,
    ) -> None:
        """Attribute structural taxonomy.go parse errors to taxonomy.go.

        A taxonomy.go missing a required classification variable raises a
        ``HarnessIntegrityError`` from ``_extract_go_string_literals`` whose
        message starts with "cannot find 'var ...'" rather than the taxonomy
        path or "cannot read ...". ``check_review_protected_paths`` must still
        attribute the diagnostic to ``taxonomy.go``, not to the harness file
        under test.
        """
        self.taxonomy_path.parent.mkdir(parents=True, exist_ok=True)
        self.taxonomy_path.write_text(
            "package taxonomy\n\n// missing var declarations\n",
            encoding="utf-8",
        )
        path = self.write_harness(
            f'env:\n  sandbox:\n    REVIEW_PROTECTED_PATHS: "{self.COMPLETE_PATHS}"\n'
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertTrue(diagnostics[0].startswith(f"{checker.TAXONOMY_RELATIVE_PATH}:"))

    def test_check_harness_file_combines_base_and_protected_paths_diagnostics(
        self,
    ) -> None:
        """Report both a bad base entry and a protected-paths violation."""
        self.write_taxonomy()
        path = self.write_harness(
            'base: "not a pinned URL"\n'
            "env:\n  sandbox:\n    REVIEW_PROTECTED_PATHS: "
            f'"{self.COMPLETE_PATHS},scripts/"\n'
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_harness_file(path)

        self.assertEqual(2, len(diagnostics))
        self.assertIn("base must be", diagnostics[0])
        self.assertIn("must not include Implementation-class path", diagnostics[1])

    def test_taxonomy_extract_ignores_comments(self) -> None:
        """Comments in taxonomy.go containing quoted strings are ignored."""
        self.taxonomy_path.parent.mkdir(parents=True, exist_ok=True)
        self.taxonomy_path.write_text(
            "package taxonomy\n\n"
            '// "LineComment.md" is not a path\n'
            "var specificationExact = map[string]bool{\n"
            '\t"Vision.md":       true, // "ExcludedLine.md"\n'
            '\t/* "ExcludedBlock.md" */ "Architecture.md": true,\n'
            "}\n\n"
            'var specificationPrefixes = []string{"spec/"}\n\n'
            "var processExact = map[string]bool{\n"
            '\t"AGENTS.md": true,\n'
            "}\n\n"
            "var processPrefixes = []string{\n"
            '\t"docs/",\n'
            '\t".fullsend/",\n'
            "}\n",
            encoding="utf-8",
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            paths = checker.load_taxonomy_protected_paths()

        self.assertIn("Vision.md", paths)
        self.assertIn("Architecture.md", paths)
        self.assertNotIn("LineComment.md", paths)
        self.assertNotIn("ExcludedLine.md", paths)
        self.assertNotIn("ExcludedBlock.md", paths)

    def test_taxonomy_extract_rejects_nested_braces(self) -> None:
        """A taxonomy variable with nested braces raises HarnessIntegrityError."""
        self.taxonomy_path.parent.mkdir(parents=True, exist_ok=True)
        self.taxonomy_path.write_text(
            "package taxonomy\n\n"
            "var specificationExact = map[string]Entry{\n"
            '\t"Vision.md": {Name: "a"},\n'
            '\t"Architecture.md": {Name: "b"},\n'
            "}\n\n"
            'var specificationPrefixes = []string{"spec/"}\n\n'
            'var processExact = map[string]bool{"AGENTS.md": true}\n\n'
            'var processPrefixes = []string{"docs/"}\n',
            encoding="utf-8",
        )
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            self.assertRaises(checker.HarnessIntegrityError) as error,
        ):
            checker.load_taxonomy_protected_paths()

        self.assertIn("unexpected nested brace", str(error.exception))
        self.assertIn("specificationExact", str(error.exception))

    def test_taxonomy_extract_rejects_unbalanced_braces(self) -> None:
        """A taxonomy variable with unbalanced braces raises HarnessIntegrityError."""
        self.taxonomy_path.parent.mkdir(parents=True, exist_ok=True)
        self.taxonomy_path.write_text(
            "package taxonomy\n\n"
            "var specificationExact = map[string]bool{\n"
            '\t"Vision.md": true,\n',
            encoding="utf-8",
        )
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            self.assertRaises(checker.HarnessIntegrityError) as error,
        ):
            checker.load_taxonomy_protected_paths()

        self.assertIn("unbalanced braces", str(error.exception))
        self.assertIn("specificationExact", str(error.exception))

    def test_sibling_env_context_missing_protected_paths_fails(self) -> None:
        """A sibling env context without REVIEW_PROTECTED_PATHS reports a diagnostic."""
        self.write_taxonomy()
        path = self.write_harness(
            "env:\n"
            "  sandbox:\n"
            f'    REVIEW_PROTECTED_PATHS: "{self.COMPLETE_PATHS}"\n'
            "  runner:\n"
            '    TIMEOUT_SECONDS: "2700"\n'
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn(
            "missing required REVIEW_PROTECTED_PATHS in env.runner",
            diagnostics[0],
        )

    def test_sandbox_env_context_missing_protected_paths_fails(self) -> None:
        """A sandbox context lacking REVIEW_PROTECTED_PATHS when runner has it fails."""
        self.write_taxonomy()
        path = self.write_harness(
            "env:\n"
            "  sandbox:\n"
            '    TIMEOUT_SECONDS: "2700"\n'
            "  runner:\n"
            f'    REVIEW_PROTECTED_PATHS: "{self.COMPLETE_PATHS}"\n'
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn(
            "missing required REVIEW_PROTECTED_PATHS in env.sandbox",
            diagnostics[0],
        )

    def test_additional_env_context_missing_protected_paths_fails(self) -> None:
        """Any additional context under env lacking REVIEW_PROTECTED_PATHS fails."""
        self.write_taxonomy()
        path = self.write_harness(
            "env:\n"
            "  sandbox:\n"
            f'    REVIEW_PROTECTED_PATHS: "{self.COMPLETE_PATHS}"\n'
            "  runner:\n"
            f'    REVIEW_PROTECTED_PATHS: "{self.COMPLETE_PATHS}"\n'
            "  worker:\n"
            '    TIMEOUT_SECONDS: "100"\n'
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn(
            "missing required REVIEW_PROTECTED_PATHS in env.worker",
            diagnostics[0],
        )

    def test_additional_protected_paths_disjoint_from_taxonomy_fixture(self) -> None:
        """ADDITIONAL_REQUIRED_PROTECTED_PATHS must stay disjoint from taxonomy fixture."""
        self.write_taxonomy()
        with patch.object(checker, "REPO_ROOT", self.root):
            taxonomy_paths = checker.load_taxonomy_protected_paths()
        overlap = taxonomy_paths & checker.ADDITIONAL_REQUIRED_PROTECTED_PATHS
        self.assertEqual(
            frozenset(),
            overlap,
            f"Taxonomy fixture overlaps with additional paths: {overlap}",
        )

    def test_real_taxonomy_disjoint_from_additional_protected_paths(self) -> None:
        """The repository's real taxonomy.go must stay disjoint from additional paths."""
        taxonomy_paths = checker.load_taxonomy_protected_paths()
        overlap = taxonomy_paths & checker.ADDITIONAL_REQUIRED_PROTECTED_PATHS
        self.assertEqual(
            frozenset(),
            overlap,
            f"Real taxonomy.go overlaps with additional paths: {overlap}",
        )

    def test_overlapping_additional_protected_paths_raises(self) -> None:
        """An overlap between taxonomy.go and additional paths fails loudly."""
        self.write_taxonomy()
        overlapping = checker.ADDITIONAL_REQUIRED_PROTECTED_PATHS | {"Vision.md"}
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.object(checker, "ADDITIONAL_REQUIRED_PROTECTED_PATHS", overlapping),
            self.assertRaises(checker.HarnessIntegrityError) as error,
        ):
            checker.required_protected_paths()
        self.assertIn("duplicates taxonomy.go path(s)", str(error.exception))
        self.assertIn("Vision.md", str(error.exception))

    def test_real_review_yaml_satisfies_the_real_taxonomy(self) -> None:
        """The checked-in review.yaml covers the checked-in taxonomy.go."""
        real_review_yaml = checker.REPO_ROOT / checker.HARNESS_DIRECTORY / "review.yaml"

        diagnostics = checker.check_review_protected_paths(real_review_yaml)

        self.assertEqual([], diagnostics)

    def test_top_level_review_protected_paths_passes(self) -> None:
        """A top-level (non-env-nested) REVIEW_PROTECTED_PATHS entry passes."""
        self.write_taxonomy()
        path = self.write_harness(f'REVIEW_PROTECTED_PATHS: "{self.COMPLETE_PATHS}"\n')

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual([], diagnostics)

    def test_top_level_review_protected_paths_missing_path_fails(self) -> None:
        """A top-level REVIEW_PROTECTED_PATHS missing a required path fails."""
        self.write_taxonomy()
        missing_paths = self.COMPLETE_PATHS.replace("docs/,", "")
        path = self.write_harness(f'REVIEW_PROTECTED_PATHS: "{missing_paths}"\n')

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("missing required taxonomy path", diagnostics[0])
        self.assertIn("docs/", diagnostics[0])

    def test_check_taxonomy_integrity_reports_diagnostic_on_overlap(self) -> None:
        """check_taxonomy_integrity reports a diagnostic naming taxonomy.go on overlap."""
        self.write_taxonomy()
        overlapping = checker.ADDITIONAL_REQUIRED_PROTECTED_PATHS | {"Vision.md"}
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.object(checker, "ADDITIONAL_REQUIRED_PROTECTED_PATHS", overlapping),
        ):
            diagnostics = checker.check_taxonomy_integrity()

        self.assertEqual(1, len(diagnostics))
        self.assertTrue(diagnostics[0].startswith(str(checker.TAXONOMY_RELATIVE_PATH)))
        self.assertIn("duplicates taxonomy.go path(s)", diagnostics[0])
        self.assertIn("Vision.md", diagnostics[0])

    def test_attribute_taxonomy_diagnostic_prefixes_unattributed_error(self) -> None:
        """_attribute_taxonomy_diagnostic prefixes errors lacking a taxonomy file prefix."""
        error = checker.HarnessIntegrityError("syntax error in taxonomy declaration")
        diagnostic = checker._attribute_taxonomy_diagnostic(error)
        self.assertEqual(
            f"{checker.TAXONOMY_RELATIVE_PATH}: syntax error in taxonomy declaration",
            diagnostic,
        )

    def test_attribute_taxonomy_diagnostic_preserves_prefixed_error(self) -> None:
        """_attribute_taxonomy_diagnostic preserves messages already prefixed with the path or read error."""
        path_msg = f"{checker.TAXONOMY_RELATIVE_PATH}: duplicate path"
        self.assertEqual(
            path_msg,
            checker._attribute_taxonomy_diagnostic(
                checker.HarnessIntegrityError(path_msg)
            ),
        )

        read_msg = f"cannot read {checker.TAXONOMY_RELATIVE_PATH} (FileNotFoundError)"
        self.assertEqual(
            read_msg,
            checker._attribute_taxonomy_diagnostic(
                checker.HarnessIntegrityError(read_msg)
            ),
        )

    def test_review_harness_basename_variant_requires_protected_paths(self) -> None:
        """Review harness variants (e.g. review-custom.yaml) require REVIEW_PROTECTED_PATHS."""
        self.write_taxonomy()
        path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/harness/review.yaml#sha256='
            + "a" * 64
            + '"\n',
            filename="review-custom.yaml",
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("missing required REVIEW_PROTECTED_PATHS", diagnostics[0])

    def test_discover_harness_files_finds_nested_files(self) -> None:
        """discover_harness_files finds harness files in subdirectories."""
        nested_dir = self.harness_dir / "subdir"
        nested_dir.mkdir(parents=True)
        nested_file = nested_dir / "review.yaml"
        nested_file.write_text('base: "foo"\n', encoding="utf-8")

        files = checker.discover_harness_files(self.root)
        self.assertIn(nested_file, files)

    def test_codeowners_location_tracked(self) -> None:
        """Confirm on-disk .github/CODEOWNERS is tracked via .github/ taxonomy prefix

        and root-level CODEOWNERS is in ADDITIONAL_REQUIRED_PROTECTED_PATHS.
        """
        real_codeowners = checker.REPO_ROOT / ".github" / "CODEOWNERS"
        self.assertTrue(
            real_codeowners.is_file(),
            f"Expected {real_codeowners} to exist on disk; if moved to root, "
            "ADDITIONAL_REQUIRED_PROTECTED_PATHS already protects bare CODEOWNERS",
        )
        self.assertIn("CODEOWNERS", checker.ADDITIONAL_REQUIRED_PROTECTED_PATHS)
        taxonomy_paths = checker.load_taxonomy_protected_paths()
        self.assertIn(".github/", taxonomy_paths)

    def test_non_review_filename_pinned_to_review_base_requires_protected_paths(
        self,
    ) -> None:
        """A non-review-named file pinned to review.yaml requires REVIEW_PROTECTED_PATHS."""
        self.write_taxonomy()
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/"
            "harness/review.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(
            f'base: "{base}"\n',
            filename="custom-agent.yaml",
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)
            file_diagnostics = checker.check_harness_file(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("missing required REVIEW_PROTECTED_PATHS", diagnostics[0])
        self.assertTrue(
            any(
                "missing required REVIEW_PROTECTED_PATHS" in d for d in file_diagnostics
            )
        )

    def test_non_review_filename_pinned_to_review_base_with_protected_paths_passes(
        self,
    ) -> None:
        """A non-review-named file pinned to review.yaml with REVIEW_PROTECTED_PATHS passes."""
        self.write_taxonomy()
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/"
            "harness/review.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(
            f'base: "{base}"\nREVIEW_PROTECTED_PATHS: "{self.COMPLETE_PATHS}"\n',
            filename="custom-agent.yaml",
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual([], diagnostics)

    def test_non_review_filename_pinned_to_non_review_base_omits_protected_paths(
        self,
    ) -> None:
        """A non-review-named file pinned to code.yaml skips REVIEW_PROTECTED_PATHS."""
        self.write_taxonomy()
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        path = self.write_harness(
            f'base: "{base}"\n',
            filename="custom-agent.yaml",
        )
        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual([], diagnostics)

    def test_cli_review_harness_without_taxonomy_fails_closed_in_main(self) -> None:
        """main() fails closed at the taxonomy gate when review.yaml is present without taxonomy.go."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/"
            "harness/review.yaml#sha256=" + "a" * 64
        )
        self.write_harness(f'base: "{base}"\n', filename="review.yaml")
        if self.taxonomy_path.exists():
            self.taxonomy_path.unlink()

        stderr = io.StringIO()
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main([])

        self.assertEqual(1, result)
        output = stderr.getvalue()
        self.assertIn(
            "ERROR: cannot read validator/internal/taxonomy/taxonomy.go", output
        )
        self.assertNotIn("missing required REVIEW_PROTECTED_PATHS", output)

    def test_cli_non_review_harness_skips_taxonomy_gate_in_main(self) -> None:
        """main() skips the taxonomy gate when no review-like harness file is present."""
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        self.write_harness(
            f'base: "{base}"\n'
            "pre_script: scripts/pre.sh\n"
            "post_script: scripts/post.sh\n",
            filename="code.yaml",
        )
        scripts_dir = self.root / ".fullsend" / "scripts"
        scripts_dir.mkdir(parents=True, exist_ok=True)
        (scripts_dir / "pre.sh").write_text("", encoding="utf-8")
        (scripts_dir / "post.sh").write_text("", encoding="utf-8")
        _write_empty_lock(self.root, self.harness_dir / "code.yaml")
        if self.taxonomy_path.exists():
            self.taxonomy_path.unlink()

        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main([])

        self.assertEqual(0, result)
        self.assertIn("Validated 1 harness file(s)", stdout.getvalue())
        self.assertEqual("", stderr.getvalue())

    def test_flow_style_env_mapping_fails_closed(self) -> None:
        """A flow-style mapping under env: fails closed with HarnessIntegrityError."""
        content = 'env: {sandbox: {REVIEW_PROTECTED_PATHS: "docs/"}}\n'
        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.parse_review_protected_paths_entries(content)
        self.assertIn("flow-style or inline values under 'env'", str(error.exception))

        path = self.write_harness(content)
        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)
        self.assertTrue(
            any("flow-style or inline values under 'env'" in d for d in diagnostics)
        )

    def test_flow_style_inside_env_context_fails_closed(self) -> None:
        """A flow-style context mapping fails closed with HarnessIntegrityError."""
        content = 'env:\n  sandbox: {REVIEW_PROTECTED_PATHS: "docs/"}\n'
        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.parse_review_protected_paths_entries(content)
        self.assertIn(
            "flow-style syntax is not supported under 'env'", str(error.exception)
        )

        path = self.write_harness(content)
        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)
        self.assertTrue(
            any(
                "flow-style syntax is not supported under 'env'" in d
                for d in diagnostics
            )
        )

    def test_tabs_in_yaml_indentation_fails_closed(self) -> None:
        """Tabs in YAML indentation fail closed with HarnessIntegrityError."""
        content = 'env:\n\tsandbox:\n\t\tREVIEW_PROTECTED_PATHS: "docs/"\n'
        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.parse_review_protected_paths_entries(content)
        self.assertIn(
            "tabs are not permitted in YAML indentation", str(error.exception)
        )

        path = self.write_harness(content)
        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)
        self.assertTrue(
            any("tabs are not permitted in YAML indentation" in d for d in diagnostics)
        )

    def test_unrecognized_structure_under_env_fails_closed(self) -> None:
        """An unrecognized sequence or key under env: fails closed with HarnessIntegrityError."""
        content = "env:\n  - sequence item\n"
        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.parse_review_protected_paths_entries(content)
        self.assertIn(
            "unrecognized or unsupported line under 'env'", str(error.exception)
        )

        path = self.write_harness(content)
        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)
        self.assertTrue(
            any(
                "unrecognized or unsupported line under 'env'" in d for d in diagnostics
            )
        )

    def test_unrecognized_line_under_env_context_fails_closed(self) -> None:
        """An unrecognized non-colon line under env.<context> fails closed."""
        content = "env:\n  sandbox:\n    invalid line without colon\n"
        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker.parse_review_protected_paths_entries(content)
        self.assertIn("unrecognized line under 'env.sandbox'", str(error.exception))

        path = self.write_harness(content)
        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)
        self.assertTrue(
            any("unrecognized line under 'env.sandbox'" in d for d in diagnostics)
        )

    def test_cli_main_handles_unreadable_file_during_needs_taxonomy_scan(self) -> None:
        """main() catches OSError when scanning files for taxonomy requirements without crashing."""
        self.write_taxonomy()
        base = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/"
            "harness/code.yaml#sha256=" + "a" * 64
        )
        code_path = self.write_harness(f'base: "{base}"\n', filename="code.yaml")

        class UnreadablePath(type(code_path)):
            def read_text(self, *args: object, **kwargs: object) -> str:
                raise PermissionError("simulated permission error")

        unreadable_file = UnreadablePath(code_path)
        stderr = io.StringIO()
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.object(
                checker, "discover_harness_files", return_value=[unreadable_file]
            ),
            contextlib.redirect_stderr(stderr),
        ):
            result = checker.main([])

        self.assertEqual(1, result)
        self.assertIn("cannot read harness YAML (PermissionError)", stderr.getvalue())

    def test_is_review_harness_basename_matches_all_variants(self) -> None:
        """_is_review_harness_basename recognizes all review harness naming variants."""
        self.assertTrue(checker._is_review_harness_basename("review.yaml"))
        self.assertTrue(checker._is_review_harness_basename("review.yml"))
        self.assertTrue(checker._is_review_harness_basename("REVIEW.YAML"))
        self.assertTrue(checker._is_review_harness_basename("review-custom.yaml"))
        self.assertTrue(checker._is_review_harness_basename("review_custom.yml"))
        self.assertTrue(checker._is_review_harness_basename(".review.yaml"))
        self.assertTrue(checker._is_review_harness_basename(".review.yml"))
        self.assertTrue(checker._is_review_harness_basename(".review-custom.yaml"))
        self.assertFalse(checker._is_review_harness_basename("code.yaml"))
        self.assertFalse(checker._is_review_harness_basename(".code.yaml"))
        self.assertFalse(checker._is_review_harness_basename("other-review.yaml"))
        self.assertFalse(checker._is_review_harness_basename("review.txt"))

    def test_dotfile_review_harness_requires_protected_paths(self) -> None:
        """A dotfile review harness (e.g. .review.yaml) requires REVIEW_PROTECTED_PATHS."""
        self.write_taxonomy()
        path = self.write_harness(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/v1.0.0/harness/review.yaml#sha256='
            + "a" * 64
            + '"\n',
            filename=".review.yaml",
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)
            file_diagnostics = checker.check_harness_file(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("missing required REVIEW_PROTECTED_PATHS", diagnostics[0])
        self.assertTrue(
            any(
                "missing required REVIEW_PROTECTED_PATHS" in d for d in file_diagnostics
            )
        )

    def test_non_review_filename_with_unparseable_base_fails_closed(self) -> None:
        """A non-review-named file with an unparseable base fails closed."""
        path = self.write_harness(
            'base: "invalid base without sha256"\n',
            filename="custom-gate.yaml",
        )

        with patch.object(checker, "REPO_ROOT", self.root):
            diagnostics = checker.check_review_protected_paths(path)

        self.assertEqual(1, len(diagnostics))
        self.assertIn("cannot determine harness role", diagnostics[0])

    def test_taxonomy_unexpected_classification_variable_fails_closed(self) -> None:
        """Declaring an unexpected classification variable in taxonomy.go fails closed."""
        self.taxonomy_path.parent.mkdir(parents=True, exist_ok=True)
        self.taxonomy_path.write_text(
            "package taxonomy\n\n"
            'var specificationExact = map[string]bool{"Vision.md": true}\n'
            'var specificationPrefixes = []string{"spec/"}\n'
            'var processExact = map[string]bool{"AGENTS.md": true}\n'
            'var processPrefixes = []string{"docs/"}\n'
            'var specificationRegexes = []string{"spec/.*"}\n',
            encoding="utf-8",
        )
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            self.assertRaises(checker.HarnessIntegrityError) as error,
        ):
            checker.load_taxonomy_protected_paths()

        self.assertIn("taxonomy structure mismatch", str(error.exception))
        self.assertIn(
            "unexpected classification variable(s): specificationRegexes",
            str(error.exception),
        )

    def test_extract_go_string_literals_reports_expected_shape_on_failure(self) -> None:
        """_extract_go_string_literals explains the expected top-level declaration shape on error."""
        source = (
            "package taxonomy\nvar (\n\tspecificationExact = "
            'map[string]bool{"Vision.md": true}\n)\n'
        )
        with self.assertRaises(checker.HarnessIntegrityError) as error:
            checker._extract_go_string_literals(source, "specificationExact")

        self.assertIn(
            "expected top-level 'var specificationExact = ...{' declaration",
            str(error.exception),
        )


class BranchSyncPinTests(unittest.TestCase):
    """The branch-sync wrapper's upstream pin agrees with the fix harness."""

    SCRIPT = b"#!/usr/bin/env bash\necho upstream\n"

    def setUp(self) -> None:
        """Create a repository root with a harness and a wrapper."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".fullsend" / "harness").mkdir(parents=True)
        (self.root / ".fullsend" / "scripts").mkdir(parents=True)
        self._write(tag="v1.2.3", sha256=hashlib.sha256(self.SCRIPT).hexdigest())

    def _write(self, tag: str, sha256: str, base_tag: str = "v1.2.3") -> None:
        """Write fix.yaml pinned at base_tag and a wrapper pinned at tag."""
        (self.root / ".fullsend" / "harness" / "fix.yaml").write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'{base_tag}/harness/fix.yaml#sha256={"a" * 64}"\n'
        )
        (self.root / ".fullsend" / "scripts" / "pre-fix-branch-sync.sh").write_text(
            f'UPSTREAM_TAG="{tag}"\nUPSTREAM_SHA256="{sha256}"\n'
        )

    def test_matching_pin_passes_offline(self) -> None:
        """A wrapper tag equal to the base tag needs no network."""
        self.assertEqual(checker.check_branch_sync_pin(self.root), [])

    def test_missing_wrapper_is_not_checked(self) -> None:
        """A repository without the wrapper has nothing to pin."""
        (self.root / ".fullsend" / "scripts" / "pre-fix-branch-sync.sh").unlink()
        self.assertEqual(checker.check_branch_sync_pin(self.root, online=True), [])

    def test_tag_mismatch_is_reported_offline(self) -> None:
        """A wrapper that lags the harness base tag is a diagnostic."""
        self._write(tag="v1.2.2", sha256="b" * 64)
        diagnostics = checker.check_branch_sync_pin(self.root)
        self.assertEqual(len(diagnostics), 1)
        self.assertIn("UPSTREAM_TAG v1.2.2 differs", diagnostics[0])

    def test_missing_pin_is_reported(self) -> None:
        """A wrapper without both pins cannot be verified."""
        (self.root / ".fullsend" / "scripts" / "pre-fix-branch-sync.sh").write_text("")
        diagnostics = checker.check_branch_sync_pin(self.root)
        self.assertIn("missing UPSTREAM_TAG or UPSTREAM_SHA256", diagnostics[0])

    def test_online_hash_match_passes(self) -> None:
        """The digest of the pinned upstream script equals the wrapper pin."""
        with patch.object(
            checker, "_fetch_pinned_content", return_value=(self.SCRIPT, [])
        ) as fetch:
            self.assertEqual(checker.check_branch_sync_pin(self.root, online=True), [])
        self.assertEqual(
            fetch.call_args.args[0],
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            "scripts/pre-fix.sh",
        )

    def test_online_stale_hash_is_reported(self) -> None:
        """A stale wrapper digest fails the online check."""
        self._write(tag="v1.2.3", sha256="c" * 64)
        with patch.object(
            checker, "_fetch_pinned_content", return_value=(self.SCRIPT, [])
        ):
            diagnostics = checker.check_branch_sync_pin(self.root, online=True)
        self.assertEqual(len(diagnostics), 1)
        self.assertIn("UPSTREAM_SHA256 mismatch", diagnostics[0])

    def test_online_fetch_failure_is_reported(self) -> None:
        """A failed download surfaces its diagnostic instead of passing."""
        with patch.object(
            checker, "_fetch_pinned_content", return_value=(None, ["fetch failed"])
        ):
            self.assertEqual(
                checker.check_branch_sync_pin(self.root, online=True),
                ["fetch failed"],
            )

    def test_offline_run_never_fetches(self) -> None:
        """The offline gate must not touch the network."""
        with patch.object(checker, "_fetch_pinned_content") as fetch:
            checker.check_branch_sync_pin(self.root)
        fetch.assert_not_called()

    def test_non_utf8_wrapper_is_reported(self) -> None:
        """Fail closed with a clean diagnostic on invalid UTF-8 (issue #855).

        The wrapper's ``read_text`` call had no exception handling at
        all; a non-UTF-8 wrapper script crashed with an unhandled
        traceback instead of reporting a diagnostic.
        """
        (self.root / ".fullsend" / "scripts" / "pre-fix-branch-sync.sh").write_bytes(
            b"\xff\xfe\x00\x00"
        )
        diagnostics = checker.check_branch_sync_pin(self.root)
        self.assertEqual(1, len(diagnostics))
        self.assertIn("cannot read wrapper script", diagnostics[0])
        self.assertIn("UnicodeDecodeError", diagnostics[0])


class CoordinatorGuardPinTests(unittest.TestCase):
    """The coordinator guard's upstream pins agree with the harnesses and lock."""

    TRIAGE = b"#!/usr/bin/env bash\necho triage\n"
    CODE = b"#!/usr/bin/env bash\necho code\n"

    def setUp(self) -> None:
        """Create a repository root with two harnesses, a guard, and a lock."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / ".fullsend" / "harness").mkdir(parents=True)
        (self.root / ".fullsend" / "scripts").mkdir(parents=True)
        self.triage_sha = hashlib.sha256(self.TRIAGE).hexdigest()
        self.code_sha = hashlib.sha256(self.CODE).hexdigest()
        self._write()

    def _write(
        self,
        tag: str = "v1.2.3",
        triage_sha: str | None = None,
        code_sha: str | None = None,
        locked_triage: str | None = None,
        base_tag: str = "v1.2.3",
    ) -> None:
        """Write both harnesses at base_tag, the guard at tag, and the lock."""
        triage_sha = triage_sha or self.triage_sha
        code_sha = code_sha or self.code_sha
        for role in ("triage", "code"):
            (self.root / ".fullsend" / "harness" / f"{role}.yaml").write_text(
                'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
                f'{base_tag}/harness/{role}.yaml#sha256={"a" * 64}"\n'
            )
        (self.root / ".fullsend" / "scripts" / "pre-coordinator-guard.sh").write_text(
            f'UPSTREAM_TAG="{tag}"\nTRIAGE_SHA256="{triage_sha}"\n'
            f'CODE_SHA256="{code_sha}"\n'
        )
        locked = {"triage": locked_triage or self.triage_sha, "code": self.code_sha}
        lines = ["version: 1", "harnesses:"]
        for role, digest in locked.items():
            lines += [
                f"  {role}:",
                "    dependencies:",
                "      - field: pre_script",
                f"        sha256: {digest}",
            ]
        (self.root / ".fullsend" / "lock.yaml").write_text("\n".join(lines) + "\n")

    def _fetch(self, url: str, _display: str) -> tuple[bytes | None, list[str]]:
        """Serve the stub upstream script named by url."""
        return (self.TRIAGE if url.endswith("pre-triage.sh") else self.CODE), []

    def test_matching_pin_passes_offline(self) -> None:
        """Matching tags and lock digests need no network."""
        with patch.object(checker, "_fetch_pinned_content") as fetch:
            self.assertEqual(checker.check_coordinator_guard_pin(self.root), [])
        fetch.assert_not_called()

    def test_missing_guard_is_not_checked(self) -> None:
        """A repository without the guard has nothing to pin."""
        (self.root / ".fullsend" / "scripts" / "pre-coordinator-guard.sh").unlink()
        self.assertEqual(
            checker.check_coordinator_guard_pin(self.root, online=True), []
        )

    def test_missing_pin_is_reported(self) -> None:
        """A guard without all pins cannot be verified."""
        (self.root / ".fullsend" / "scripts" / "pre-coordinator-guard.sh").write_text(
            'UPSTREAM_TAG="v1.2.3"\n'
        )
        diagnostics = checker.check_coordinator_guard_pin(self.root)
        self.assertIn("missing UPSTREAM_TAG or upstream SHA256", diagnostics[0])

    def test_tag_mismatch_is_reported_for_each_harness(self) -> None:
        """A guard tag that lags both harness base tags is two diagnostics."""
        self._write(tag="v1.2.2")
        diagnostics = checker.check_coordinator_guard_pin(self.root)
        self.assertEqual(len(diagnostics), 2)
        self.assertTrue(all("UPSTREAM_TAG v1.2.2 differs" in d for d in diagnostics))

    def test_lock_digest_mismatch_is_reported_offline(self) -> None:
        """A guard digest that differs from the locked pre_script is reported."""
        self._write(locked_triage="d" * 64)
        diagnostics = checker.check_coordinator_guard_pin(self.root)
        self.assertEqual(len(diagnostics), 1)
        self.assertIn("TRIAGE_SHA256", diagnostics[0])
        self.assertIn("lock.yaml", diagnostics[0])

    def test_online_hash_match_checks_both_upstream_urls(self) -> None:
        """Both upstream scripts are fetched at the pinned tag and match."""
        base = "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/scripts"
        with patch.object(
            checker, "_fetch_pinned_content", side_effect=self._fetch
        ) as fetch:
            self.assertEqual(
                checker.check_coordinator_guard_pin(self.root, online=True), []
            )
        self.assertEqual(
            [call.args[0] for call in fetch.call_args_list],
            [
                f"{base}/pre-triage.sh",
                f"{base}/pre-code.sh",
            ],
        )

    def test_online_stale_hash_is_reported(self) -> None:
        """A stale digest for either script fails the online check."""
        self._write(code_sha="c" * 64, locked_triage=None)
        (self.root / ".fullsend" / "lock.yaml").write_text(
            (self.root / ".fullsend" / "lock.yaml")
            .read_text()
            .replace(self.code_sha, "c" * 64)
        )
        with patch.object(checker, "_fetch_pinned_content", side_effect=self._fetch):
            diagnostics = checker.check_coordinator_guard_pin(self.root, online=True)
        self.assertEqual(len(diagnostics), 1)
        self.assertIn("CODE_SHA256 mismatch for pre-code.sh", diagnostics[0])

    def test_online_fetch_failure_is_reported(self) -> None:
        """A failed download surfaces its diagnostic instead of passing."""
        with patch.object(
            checker, "_fetch_pinned_content", return_value=(None, ["fetch failed"])
        ):
            self.assertEqual(
                checker.check_coordinator_guard_pin(self.root, online=True),
                ["fetch failed", "fetch failed"],
            )

    def test_non_utf8_guard_is_reported(self) -> None:
        """Fail closed with a clean diagnostic on invalid UTF-8 (issue #855).

        The guard's ``read_text`` call had no exception handling at
        all; a non-UTF-8 guard script crashed with an unhandled
        traceback instead of reporting a diagnostic.
        """
        (self.root / ".fullsend" / "scripts" / "pre-coordinator-guard.sh").write_bytes(
            b"\xff\xfe\x00\x00"
        )
        diagnostics = checker.check_coordinator_guard_pin(self.root)
        self.assertEqual(1, len(diagnostics))
        self.assertIn("cannot read guard script", diagnostics[0])
        self.assertIn("UnicodeDecodeError", diagnostics[0])


class StandaloneSandboxPinTests(unittest.TestCase):
    """The standalone harness sandbox pins agree with the pinned release."""

    POLICY_BYTES = b"policy: base\n"
    POLICY_URL = (
        "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/policies/base.yaml"
    )
    POLICY_SHA256 = hashlib.sha256(POLICY_BYTES).hexdigest()
    UPSTREAM_URL = (
        "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/harness/retro.yaml"
    )
    IMAGE_DIGEST = "a" * 64
    UPSTREAM_IMAGE = (
        b"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:" + b"a" * 64 + b"\n"
    )

    def setUp(self) -> None:
        """Create a repository root with a standalone harness."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.harness_dir = self.root / ".fullsend" / "harness"
        self.harness_dir.mkdir(parents=True)
        self._write_standalone()

    def _standalone_content(
        self,
        *,
        role: str | None = "retro",
        policy: str | None = None,
    ) -> str:
        """Build the standalone harness body from the pinned parts."""
        if policy is None:
            policy = f'"{self.POLICY_URL}#sha256={self.POLICY_SHA256}"'
        lines = []
        if role is not None:
            lines.append(f"role: {role}")
        lines.append(f"policy: {policy}")
        lines.append(
            f"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{self.IMAGE_DIGEST}"
        )
        return "\n".join(lines) + "\n"

    def _write_standalone(self, content: str | None = None) -> Path:
        """Write protobot-coordinator.yaml and return its path."""
        path = self.harness_dir / "protobot-coordinator.yaml"
        path.write_text(
            content if content is not None else self._standalone_content(),
            encoding="utf-8",
        )
        return path

    def _fake_fetch(
        self,
        upstream: bytes = UPSTREAM_IMAGE,
        policy_bytes: bytes = POLICY_BYTES,
    ):
        """Return a _fetch_pinned_content fake keyed on the pinned URLs."""

        def fetch(url: str, display_path: str, **_kwargs: object):
            if url == self.POLICY_URL:
                return policy_bytes, []
            if url == self.UPSTREAM_URL:
                return upstream, []
            raise AssertionError(f"unexpected fetch URL: {url}")

        return fetch

    def test_fresh_pins_produce_no_diagnostics(self) -> None:
        """Fresh pins agree with the pinned upstream release."""
        with patch.object(
            checker, "_fetch_pinned_content", side_effect=self._fake_fetch()
        ):
            self.assertEqual(
                checker.check_standalone_sandbox_pin(self.root, online=True), []
            )

    def test_stale_image_digest_is_reported(self) -> None:
        """A stale image digest names the pinned and upstream references."""
        upstream_image = (
            b"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:" + b"c" * 64 + b"\n"
        )
        pinned_reference = (
            f"ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{self.IMAGE_DIGEST}"
        )
        upstream_reference = f"ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{'c' * 64}"
        with patch.object(
            checker,
            "_fetch_pinned_content",
            side_effect=self._fake_fetch(upstream=upstream_image),
        ):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual(len(diagnostics), 1)
        self.assertIn(
            "sandbox image digest does not match fullsend-ai/agents v1.2.3 "
            "harness/retro.yaml",
            diagnostics[0],
        )
        self.assertIn(f"pinned {pinned_reference}", diagnostics[0])
        self.assertIn(f"expected {upstream_reference}", diagnostics[0])

    def test_stale_policy_hash_is_reported(self) -> None:
        """A stale policy fragment disagrees with the upstream policy bytes."""
        self._write_standalone(
            self._standalone_content(policy=f'"{self.POLICY_URL}#sha256={"0" * 64}"')
        )
        with patch.object(
            checker, "_fetch_pinned_content", side_effect=self._fake_fetch()
        ):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual(len(diagnostics), 1)
        self.assertIn("policy SHA-256 mismatch for pinned policy URL", diagnostics[0])
        self.assertIn(f"expected {'0' * 64}", diagnostics[0])
        self.assertIn(f"got {self.POLICY_SHA256}", diagnostics[0])

    def test_offline_run_never_fetches(self) -> None:
        """The offline gate must not touch the network."""
        with (
            patch.object(checker, "_fetch_pinned_content") as fetch,
            patch.object(checker.urllib.request, "build_opener") as build_opener,
        ):
            self.assertEqual(checker.check_standalone_sandbox_pin(self.root), [])
        fetch.assert_not_called()
        build_opener.assert_not_called()

    def test_missing_standalone_harness_is_not_checked(self) -> None:
        """A repository without a standalone harness has nothing to check."""
        (self.harness_dir / "protobot-coordinator.yaml").unlink()
        with patch.object(checker, "_fetch_pinned_content") as fetch:
            self.assertEqual(
                checker.check_standalone_sandbox_pin(self.root, online=True), []
            )
        fetch.assert_not_called()

    def test_base_backed_coordinator_is_not_checked_as_standalone(self) -> None:
        """A name-gated harness with a top-level base: pin is base-backed."""
        base_pin = (
            "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/"
            f"harness/review.yaml#sha256={'b' * 64}"
        )
        self._write_standalone(f'base: "{base_pin}"\n')
        with patch.object(checker, "_fetch_pinned_content") as fetch:
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual([], diagnostics)
        fetch.assert_not_called()

    def test_missing_role_is_reported(self) -> None:
        """A standalone harness without a role cannot pin its release."""
        self._write_standalone(self._standalone_content(role=None))
        with patch.object(checker, "_fetch_pinned_content") as fetch:
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertIn("missing top-level role entry", diagnostics[0])
        fetch.assert_not_called()

    def test_missing_image_is_reported(self) -> None:
        """A standalone harness without an image cannot pin its sandbox."""
        self._write_standalone(
            f'role: retro\npolicy: "{self.POLICY_URL}#sha256={self.POLICY_SHA256}"\n'
        )
        with patch.object(checker, "_fetch_pinned_content") as fetch:
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertIn("missing top-level image entry", diagnostics[0])
        fetch.assert_not_called()

    def test_malformed_policy_is_reported(self) -> None:
        """A policy URL outside the pinned release shape is a diagnostic."""
        self._write_standalone(
            self._standalone_content(
                policy=f'"https://example.com/policies/base.yaml#sha256={"0" * 64}"'
            )
        )
        with patch.object(checker, "_fetch_pinned_content") as fetch:
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertIn("malformed top-level policy entry", diagnostics[0])
        fetch.assert_not_called()

    def test_upstream_harness_without_image_is_reported(self) -> None:
        """An upstream harness without an image cannot anchor the pin."""
        with patch.object(
            checker,
            "_fetch_pinned_content",
            side_effect=self._fake_fetch(upstream=b"agent: agents/retro.md\n"),
        ):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual(len(diagnostics), 1)
        self.assertIn("has no top-level image digest", diagnostics[0])

    def test_upstream_harness_invalid_yaml_is_reported(self) -> None:
        """A non-YAML upstream harness surfaces the parser message."""
        with patch.object(
            checker,
            "_fetch_pinned_content",
            side_effect=self._fake_fetch(upstream=b"image: [unclosed\n"),
        ):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual(len(diagnostics), 1)
        self.assertIn("is not valid YAML (", diagnostics[0])
        self.assertTrue(diagnostics[0].rstrip().endswith(")"))

    def test_fetch_failure_is_reported_not_raised(self) -> None:
        """A failed upstream download surfaces its diagnostic, not an error."""

        def fetch(url: str, display_path: str, **_kwargs: object):
            if url == self.POLICY_URL:
                return self.POLICY_BYTES, []
            return None, ["fetch failed"]

        with patch.object(checker, "_fetch_pinned_content", side_effect=fetch):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual(diagnostics, ["fetch failed"])

    def test_same_digest_other_repository_is_reported(self) -> None:
        """A different repository with the same digest is not accepted."""
        self._write_standalone(
            f'role: retro\npolicy: "{self.POLICY_URL}#sha256={self.POLICY_SHA256}"\n'
            f"image: ghcr.io/other/other-sandbox@sha256:{self.IMAGE_DIGEST}\n"
        )
        with patch.object(
            checker, "_fetch_pinned_content", side_effect=self._fake_fetch()
        ):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual(len(diagnostics), 1)
        self.assertIn("sandbox image digest does not match", diagnostics[0])
        self.assertIn(
            f"pinned ghcr.io/other/other-sandbox@sha256:{self.IMAGE_DIGEST}",
            diagnostics[0],
        )
        self.assertIn(
            "expected ghcr.io/fullsend-ai/fullsend-sandbox@sha256:" + self.IMAGE_DIGEST,
            diagnostics[0],
        )

    def test_empty_repository_image_reference_is_reported(self) -> None:
        """An image reference with no repository part is malformed."""
        self._write_standalone(
            f'role: retro\npolicy: "{self.POLICY_URL}#sha256={self.POLICY_SHA256}"\n'
            f"image: @sha256:{self.IMAGE_DIGEST}\n"
        )
        with patch.object(checker, "_fetch_pinned_content") as fetch:
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertTrue(
            any("malformed top-level image entry" in d for d in diagnostics),
            f"Expected malformed image diagnostic, got: {diagnostics}",
        )
        fetch.assert_not_called()

    def test_dotdot_role_is_rejected(self) -> None:
        """A role of `..` cannot name a safe upstream harness path."""
        self._write_standalone(self._standalone_content(role=".."))
        with patch.object(checker, "_fetch_pinned_content") as fetch:
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertTrue(
            any("malformed top-level role entry" in d for d in diagnostics),
            f"Expected malformed role diagnostic, got: {diagnostics}",
        )
        fetch.assert_not_called()

    def test_policy_tag_mismatch_with_harness_base_tag_is_reported(self) -> None:
        """A partial upgrade leaves the standalone policy tag behind."""
        (self.harness_dir / "code.yaml").write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v2.0.0/harness/code.yaml#sha256={"a" * 64}"\n',
            encoding="utf-8",
        )
        with patch.object(
            checker, "_fetch_pinned_content", side_effect=self._fake_fetch()
        ):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual(
            [
                "policy tag v1.2.3 does not match harness base tag v2.0.0",
            ],
            [d.split(": ", maxsplit=1)[1] for d in diagnostics],
        )

    def test_policy_tag_matching_harness_base_tag_is_accepted(self) -> None:
        """The standalone policy tag may match the harness base tag."""
        (self.harness_dir / "code.yaml").write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.2.3/harness/code.yaml#sha256={"a" * 64}"\n',
            encoding="utf-8",
        )
        with patch.object(
            checker, "_fetch_pinned_content", side_effect=self._fake_fetch()
        ):
            self.assertEqual(
                checker.check_standalone_sandbox_pin(self.root, online=True), []
            )

    def test_mixed_base_tags_emit_one_diagnostic(self) -> None:
        """Non-standalone harnesses on different tags are reported once."""
        (self.harness_dir / "code.yaml").write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.2.3/harness/code.yaml#sha256={"a" * 64}"\n',
            encoding="utf-8",
        )
        (self.harness_dir / "fix.yaml").write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v2.0.0/harness/fix.yaml#sha256={"b" * 64}"\n',
            encoding="utf-8",
        )
        with patch.object(
            checker, "_fetch_pinned_content", side_effect=self._fake_fetch()
        ):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual(
            [".fullsend/harness: harness base tags disagree (v1.2.3, v2.0.0)"],
            diagnostics,
        )

    def test_base_backed_coordinator_base_tag_disagreement_triggers_diagnostic(
        self,
    ) -> None:
        """A mismatched base-backed coordinator tag surfaces the disagreement.

        Regression test for PR #1038 review finding N2: ``_harness_base_tags``
        must not skip a base-backed ``protobot-coordinator.yaml`` when
        collecting fleet base tags, and that discovery must actually reach
        ``check_standalone_sandbox_pin``'s ``len(base_tags) > 1`` diagnostic,
        not just the tag-discovery helper tested in isolation by
        ``test_harness_base_tags_includes_base_backed_coordinator``.
        """
        (self.harness_dir / "protobot-coordinator.yaml").rename(
            self.harness_dir / "protobot-coordinator.yml"
        )
        (self.harness_dir / "code.yaml").write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.2.3/harness/code.yaml#sha256={"a" * 64}"\n',
            encoding="utf-8",
        )
        (self.harness_dir / "protobot-coordinator.yaml").write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v2.0.0/harness/protobot-coordinator.yaml#sha256={"b" * 64}"\n',
            encoding="utf-8",
        )
        with patch.object(
            checker, "_fetch_pinned_content", side_effect=self._fake_fetch()
        ):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual(
            [".fullsend/harness: harness base tags disagree (v1.2.3, v2.0.0)"],
            diagnostics,
        )

    def test_single_base_tag_from_multiple_files_still_compares(self) -> None:
        """One shared base tag across files keeps the policy tag comparison."""
        (self.harness_dir / "code.yaml").write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v2.0.0/harness/code.yaml#sha256={"a" * 64}"\n',
            encoding="utf-8",
        )
        (self.harness_dir / "fix.yaml").write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v2.0.0/harness/fix.yaml#sha256={"b" * 64}"\n',
            encoding="utf-8",
        )
        with patch.object(
            checker, "_fetch_pinned_content", side_effect=self._fake_fetch()
        ):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual(
            [
                "policy tag v1.2.3 does not match harness base tag v2.0.0",
            ],
            [d.split(": ", maxsplit=1)[1] for d in diagnostics],
        )

    def test_no_base_tags_stay_silent(self) -> None:
        """No non-standalone harnesses means no tag comparison diagnostic."""
        with patch.object(
            checker, "_fetch_pinned_content", side_effect=self._fake_fetch()
        ):
            diagnostics = checker.check_standalone_sandbox_pin(self.root, online=True)
        self.assertEqual([], diagnostics)

    def test_base_harness_with_image_is_not_checked(self) -> None:
        """A base harness with an image line is outside this check."""
        (self.harness_dir / "protobot-coordinator.yaml").unlink()
        (self.harness_dir / "code.yaml").write_text(
            'base: "https://raw.githubusercontent.com/fullsend-ai/agents/'
            f'v1.2.3/harness/code.yaml#sha256={"a" * 64}"\n'
            f"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{self.IMAGE_DIGEST}\n",
            encoding="utf-8",
        )
        with patch.object(checker, "_fetch_pinned_content") as fetch:
            self.assertEqual(
                checker.check_standalone_sandbox_pin(self.root, online=True), []
            )
        fetch.assert_not_called()


class StandaloneSandboxPinMainTests(unittest.TestCase):
    """The online main() gate fails when a standalone pin is stale."""

    POLICY_BYTES = b"policy: base\n"
    POLICY_URL = (
        "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/policies/base.yaml"
    )
    POLICY_SHA256 = hashlib.sha256(POLICY_BYTES).hexdigest()
    UPSTREAM_URL = (
        "https://raw.githubusercontent.com/fullsend-ai/agents/v1.2.3/harness/retro.yaml"
    )
    UPSTREAM_IMAGE = (
        b"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:" + b"a" * 64 + b"\n"
    )
    FRESH_IMAGE_DIGEST = "a" * 64
    STALE_IMAGE_DIGEST = "d" * 64

    def setUp(self) -> None:
        """Create a temporary repository root with one standalone harness."""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.harness_dir = self.root / ".fullsend" / "harness"
        self.harness_dir.mkdir(parents=True)
        agent_dir = self.root / ".fullsend" / "agents"
        agent_dir.mkdir(parents=True)
        (agent_dir / "protobot-coordinator.md").write_text(
            _STUB_AGENT_FRONTMATTER, encoding="utf-8"
        )
        env_dir = self.root / ".fullsend" / "env"
        env_dir.mkdir(parents=True)
        (env_dir / "gcp-vertex.env").write_text("", encoding="utf-8")

    def _write_standalone(self, image_digest: str) -> Path:
        """Write protobot-coordinator.yaml with the given image digest."""
        path = self.harness_dir / "protobot-coordinator.yaml"
        path.write_text(
            "role: retro\n"
            "agent: agents/protobot-coordinator.md\n"
            "privilege_levels:\n"
            "  pre_script: read\n"
            "  runtime: read\n"
            "  post_script: write\n"
            f'policy: "{self.POLICY_URL}#sha256={self.POLICY_SHA256}"\n'
            f"image: ghcr.io/fullsend-ai/fullsend-sandbox@sha256:{image_digest}\n"
            "host_files:\n"
            "  - src: env/gcp-vertex.env\n"
            "    dest: /sandbox/workspace/.env.d/gcp-vertex.env\n"
            "    expand: true\n"
            "  - src: ${GOOGLE_APPLICATION_CREDENTIALS}\n"
            "    dest: /tmp/.gcp-credentials.json\n"
            "    optional: true\n"
            "  - src: ${GCP_OIDC_TOKEN_FILE}\n"
            "    dest: /sandbox/workspace/.gcp-oidc-token\n"
            "    optional: true\n",
            encoding="utf-8",
        )
        return path

    def _fake_fetch(
        self, url: str, display_path: str, **_kwargs: object
    ) -> tuple[bytes, list[str]]:
        """Return fresh upstream bytes for the pinned URLs."""
        if url == self.POLICY_URL:
            return self.POLICY_BYTES, []
        if url == self.UPSTREAM_URL:
            return self.UPSTREAM_IMAGE, []
        raise AssertionError(f"unexpected fetch URL: {url}")

    def _run_main_online(self) -> tuple[int, str, str]:
        """Run main(['--online']) against the temporary root."""
        with (
            patch.object(checker, "REPO_ROOT", self.root),
            patch.object(
                checker, "_fetch_pinned_content", side_effect=self._fake_fetch
            ),
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            result = checker.main(["--online"])
        return result, output.getvalue(), error.getvalue()

    def test_main_online_reports_stale_standalone_pin(self) -> None:
        """A stale standalone pin makes main exit 1 with an ERROR diagnostic."""
        self._write_standalone(self.STALE_IMAGE_DIGEST)
        result, _output, error = self._run_main_online()
        self.assertEqual(1, result, f"expected exit 1, stderr: {error}")
        self.assertIn("ERROR:", error)
        self.assertIn("sandbox image digest does not match", error)

    def test_main_online_fresh_pin_exits_zero(self) -> None:
        """A fresh standalone pin makes main exit 0."""
        self._write_standalone(self.FRESH_IMAGE_DIGEST)
        result, output, error = self._run_main_online()
        self.assertEqual(0, result, f"expected exit 0, stderr: {error}")
        self.assertIn("Validated 1 harness file(s)", output)


class HarnessShellCompatibilityTests(unittest.TestCase):
    """static Bash 3.2/5.x compatibility of .fullsend/scripts/*.sh:

    (1) no Bash 4+ constructs that parse under `bash3.2 -n` but fail only
        at runtime (regex): case-modification expansions, the mapfile/
        readarray/coproc builtins, associative-array declare flags, the
        `|&` and `&>>` redirection shorthands, and `${var@X}` parameter
        transformations,
    (2) every EXIT trap is `trap cleanup EXIT` with a status-preserving
        cleanup(),
    (3) the prologue parses and the EXIT trap behaves under both bash 5.x
        and bash 3.2 for an injected explicit `exit 3`.

    Script bodies are not executed under 3.2 except the guard's dynamic
    suite in test_pre_coordinator_guard.py.
    """

    SCRIPTS_DIR = checker.REPO_ROOT / ".fullsend" / "scripts"
    BASH4_CASE_MOD = re.compile(
        r"\$\{[!]?(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*])(\[[^]]*\])?(,,|\^\^|,|\^)"
    )
    # Bash 4+ constructs that `bash3.2 -n` parses without error (issue
    # #1033, following PR #1031 review finding N1): bash3.2 rejects only
    # unknown-option syntax errors at parse time, not unknown builtins or
    # parameter expansions, so these fail silently under a parse-only
    # check and abort at runtime instead.
    BASH4_MAPFILE_BUILTIN = re.compile(r"\b(?:mapfile|readarray|coproc)\b")
    BASH4_ASSOC_ARRAY_DECLARE = re.compile(
        r"\b(?:declare|local|typeset|readonly)\s+(?:-\S+\s+)*-[a-zA-Z]*A"
    )
    BASH4_PIPE_BOTH_REDIRECT = re.compile(r"\|&")
    BASH4_APPEND_BOTH_REDIRECT = re.compile(r"&>>")
    BASH4_PARAM_TRANSFORM = re.compile(
        r"\$\{[!]?(?:[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*#?$-])(\[[^]]*\])?@[a-zA-Z]\}"
    )
    BASH4_RUNTIME_FAILING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
        ("case-modification expansion", BASH4_CASE_MOD),
        ("mapfile/readarray/coproc builtin", BASH4_MAPFILE_BUILTIN),
        ("associative-array declare flag", BASH4_ASSOC_ARRAY_DECLARE),
        ("|& pipe-both redirection", BASH4_PIPE_BOTH_REDIRECT),
        ("&>> append-both redirection", BASH4_APPEND_BOTH_REDIRECT),
        ("${var@X} parameter transformation", BASH4_PARAM_TRANSFORM),
    )

    def _discover_scripts(self) -> list[Path]:
        scripts = sorted(self.SCRIPTS_DIR.glob("*.sh"))
        self.assertTrue(
            scripts,
            f"expected at least one .sh script under {self.SCRIPTS_DIR}, "
            "actual: none found",
        )
        return scripts

    @staticmethod
    def _relative(path: Path) -> str:
        return path.relative_to(checker.REPO_ROOT).as_posix()

    @staticmethod
    def _shell_legs() -> list[tuple[str, str | None]]:
        """Return (label, path) for bash (required) and bash3.2 (optional)."""
        bash32 = host_tool.resolve_host_binary("bash3.2")
        if bash32 is None:
            bash32 = host_tool.resolve_host_binary("bash-3.2")
        return [("bash", host_tool.require_host_binary("bash")), ("bash3.2", bash32)]

    def _shell_or_skip(self, label: str, shell: str | None) -> str | None:
        """Resolve one shell leg; honor PROTOBOT_REQUIRE_BASH32 for bash3.2."""
        if shell is not None:
            return shell
        if os.environ.get("PROTOBOT_REQUIRE_BASH32") == "1":
            # The CI pre-commit job installs bash3.2 (issue #959); fail loudly
            # if the install regresses instead of silently bypassing the
            # compatibility suite.
            self.fail(
                "PROTOBOT_REQUIRE_BASH32=1 but neither bash3.2 nor "
                "bash-3.2 was found on PATH"
            )
        # The gate rehearsal treats a skipped test as a failure, so the
        # caller skips just this leg instead of using skipTest.
        return None

    @staticmethod
    def _run_copy(dest_dir: str, script: Path, content: str) -> Path:
        dest = Path(dest_dir) / script.name
        dest.write_text(content, encoding="utf-8")
        return dest

    @staticmethod
    def _stubbed_guard_env(env: dict[str, str]) -> None:
        """Apply the triage-path fixture for pre-coordinator-guard.sh to env.

        The guard installs its EXIT trap only after environment validation,
        so an injected line after the trap is unreachable unless the guard
        is allowed to reach the trap line. The shared fakebin's gh stub
        returns empty output for the one triage-path label read, so the
        guard proceeds to `work_dir=$(mktemp -d)` and the trap.
        """
        env.pop("FULLSEND_COORDINATOR_STATUS_ISSUE", None)
        env.update(
            {
                "COORDINATOR_GUARD_UPSTREAM": "triage",
                "ISSUE_URL": "https://github.com/example/repo/issues/1",
                "LABEL_LOOKUP_DELAY": "0",
            }
        )

    @staticmethod
    def _build_fakebin(fakebin: Path) -> None:
        """Create a hermetic fakebin: stubs for arg-less tools and symlinks
        to required real host binaries."""
        fakebin.mkdir()
        stub = "#!/bin/sh\nexit 0\n"
        for name in ("gh", "jq", "sha256sum"):
            # Only probed with `command -v` before the injected failure
            # fires; the stub gh also satisfies the guard's one triage-path
            # label read (exit 0, empty output).
            tool = fakebin / name
            tool.write_text(stub, encoding="utf-8")
            tool.chmod(0o755)
        for name in ("mktemp", "mkdir", "git", "python3", "rm", "grep"):
            # rm runs in every cleanup(); grep runs in the guard's triage
            # path. Scripts need both under a minimal PATH.
            (fakebin / name).symlink_to(host_tool.require_host_binary(name))

    def _run_script_copy(
        self,
        script: Path,
        content: str,
        label: str,
        shell: str | None,
        stub_guard_env: bool = False,
    ) -> subprocess.CompletedProcess[bytes] | None:
        shell = self._shell_or_skip(label, shell)
        if shell is None:
            return None
        with tempfile.TemporaryDirectory() as tmp:
            fakebin = Path(tmp) / "fakebin"
            self._build_fakebin(fakebin)
            env = os.environ.copy()
            # Never inherit the caller's workspace: an injected failure in a
            # copied script runs cleanup() against this directory, not a
            # developer checkout or self-hosted runner.
            workspace = Path(tmp) / "workspace"
            workspace.mkdir(exist_ok=True)
            env["GITHUB_WORKSPACE"] = str(workspace)
            env["CI_PROJECT_DIR"] = str(workspace)
            env["GITHUB_SIGNED_COMMITS"] = "false"
            env["PATH"] = str(fakebin) + os.pathsep + env.get("PATH", "")
            if stub_guard_env:
                self._stubbed_guard_env(env)
            dest = self._run_copy(tmp, script, content)
            try:
                return subprocess.run(
                    [shell, str(dest)],
                    capture_output=True,
                    timeout=60,
                    env=env,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                raise AssertionError(
                    f"expected {script.name} under {label} ({shell}) "
                    f"to finish within the 60s timeout, actual: timed out"
                ) from None

    @staticmethod
    def _is_bash_3_2(shell: str) -> bool:
        """Return True if `shell` reports a Bash 3.2 version banner."""
        try:
            result = subprocess.run(
                [shell, "--version"],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except OSError:
            return False
        except subprocess.TimeoutExpired:
            raise AssertionError(
                f"expected {shell} --version to finish within the 10s "
                f"timeout, actual: timed out"
            ) from None
        banner = result.stdout.decode(errors="replace").splitlines()[:1]
        return bool(banner) and "version 3.2" in banner[0]

    def _insert_after_trap(self, script: Path, rel: str, inserted: str) -> str:
        """Return the script text with exactly one `inserted` line after the
        EXIT trap."""
        text = script.read_text(encoding="utf-8")
        lines = text.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if re.match(r"^trap cleanup EXIT\s*$", line):
                lines.insert(index + 1, inserted)
                return "".join(lines)
        self.fail(
            f"expected a line matching '^trap cleanup EXIT\\s*$' in {rel}, "
            "actual: none found"
        )

    def test_no_bash4_runtime_failing_constructs(self) -> None:
        for script in self._discover_scripts():
            rel = self._relative(script)
            with self.subTest(script=rel):
                lines = script.read_text(encoding="utf-8").splitlines()
                offenders = [
                    f"{match.group(0)!r} on line {lineno} ({name}): {line.rstrip()!r}"
                    for name, pattern in self.BASH4_RUNTIME_FAILING_PATTERNS
                    for lineno, line in enumerate(lines, start=1)
                    for match in pattern.finditer(line)
                ]
                self.assertEqual(
                    [],
                    offenders,
                    f"expected no Bash 4+ runtime-failing construct in "
                    f"{rel}, actual: {'; '.join(offenders)}",
                )

    def test_case_modification_regex_matches_indirect_and_subscript_forms(
        self,
    ) -> None:
        matches = (
            "${var,,}",
            "${var^^}",
            "${var,}",
            "${var^}",
            "${names[@],,}",
            "${names[*]^^}",
            "${a[k+1],}",
            "${!name^}",
            "${!name,,}",
            "${1,,}",
            "${2^^}",
            "${0^^}",
            "${@^^}",
            "${*,,}",
        )
        must_not_match = ("${joined:+, }", "${var:-x}", "${#var}", "${var}", "${1:-}")
        for case in matches:
            with self.subTest(case=case, expected="match"):
                self.assertIsNotNone(
                    self.BASH4_CASE_MOD.search(case),
                    f"expected BASH4_CASE_MOD {self.BASH4_CASE_MOD.pattern!r} "
                    f"to match {case!r}, actual: no match found",
                )
        for case in must_not_match:
            with self.subTest(case=case, expected="no match"):
                self.assertIsNone(
                    self.BASH4_CASE_MOD.search(case),
                    f"expected BASH4_CASE_MOD {self.BASH4_CASE_MOD.pattern!r} "
                    f"not to match {case!r}, actual: it matched",
                )

    def test_bash4_runtime_failing_patterns_match_positive_and_negative_cases(
        self,
    ) -> None:
        """Each non-case-modification pattern in
        BASH4_RUNTIME_FAILING_PATTERNS detects its banned construct and
        allows valid Bash 3.2 syntax (issue #1033, following PR #1031
        review finding N1)."""
        matches = (
            ("mapfile/readarray/coproc builtin", "mapfile -t items < input.txt"),
            ("mapfile/readarray/coproc builtin", "readarray -t lines"),
            ("mapfile/readarray/coproc builtin", "coproc my_proc { cmd; }"),
            ("associative-array declare flag", "declare -A assoc_map"),
            ("associative-array declare flag", "declare -gA global_map"),
            ("associative-array declare flag", "declare -r -A x"),
            ("associative-array declare flag", "local -A m"),
            ("associative-array declare flag", "typeset -A m"),
            ("|& pipe-both redirection", "command1 |& command2"),
            ("&>> append-both redirection", "command &>> output.log"),
            ("${var@X} parameter transformation", "${var@U}"),
            ("${var@X} parameter transformation", "${!name@Q}"),
            ("${var@X} parameter transformation", "${arr[0]@Q}"),
            ("${var@X} parameter transformation", "${arr[@]@Q}"),
            ("${var@X} parameter transformation", "${1@Q}"),
            ("${var@X} parameter transformation", "${2@Q}"),
            ("${var@X} parameter transformation", "${@@Q}"),
            ("${var@X} parameter transformation", "${*@Q}"),
            ("${var@X} parameter transformation", "${-@Q}"),
            ("${var@X} parameter transformation", "${?@Q}"),
            ("${var@X} parameter transformation", "${#@Q}"),
            ("${var@X} parameter transformation", "${$@Q}"),
        )
        must_not_match = (
            "declare -a indexed_array",
            "local -a indexed_array",
            "typeset -a indexed_array",
            "command1 2>&1 | command2",
            "command >> output.log 2>&1",
            "${var:-default}",
            "${#var}",
            "${var%suffix}",
            "${arr[0]}",
            "${arr[@]}",
        )
        for expected_pattern, case in matches:
            with self.subTest(case=case, expected=expected_pattern):
                hits = [
                    name
                    for name, pattern in self.BASH4_RUNTIME_FAILING_PATTERNS
                    if pattern.search(case)
                ]
                self.assertEqual(
                    [expected_pattern],
                    hits,
                    f"expected only {expected_pattern!r} to match {case!r}, "
                    f"actual: {hits!r}",
                )
        for case in must_not_match:
            with self.subTest(case=case, expected="no match"):
                hits = [
                    name
                    for name, pattern in self.BASH4_RUNTIME_FAILING_PATTERNS
                    if pattern.search(case)
                ]
                self.assertEqual(
                    [],
                    hits,
                    f"expected no BASH4_RUNTIME_FAILING_PATTERNS entry to "
                    f"match {case!r}, actual: matched by {hits!r}",
                )

    def test_exit_trap_preserves_original_status(self) -> None:
        trap_pattern = re.compile(r"^\s*trap\s+.*\bEXIT\b")
        cleanup_pattern = re.compile(r"(?ms)^cleanup\(\)\s*\{(?P<body>.*?)^\}")
        for script in self._discover_scripts():
            rel = self._relative(script)
            with self.subTest(script=rel):
                text = script.read_text(encoding="utf-8")
                trap_lines = [
                    line for line in text.splitlines() if trap_pattern.match(line)
                ]
                self.assertTrue(
                    trap_lines,
                    f"expected an EXIT trap line in {rel}, actual: none found",
                )
                stripped = [line.strip() for line in trap_lines]
                self.assertEqual(
                    ["trap cleanup EXIT"] * len(stripped),
                    stripped,
                    f"expected trap cleanup EXIT in {rel}, actual: {stripped!r}",
                )
                match = cleanup_pattern.search(text)
                self.assertIsNotNone(
                    match,
                    f"expected cleanup() {{ ... }} in {rel}, "
                    "actual: no cleanup() function definition found",
                )
                assert match is not None
                body = match.group("body")
                for literal in ("local status=$?", 'exit "${status}"'):
                    self.assertIn(
                        literal,
                        body,
                        f"expected cleanup() body in {rel} to contain "
                        f"{literal!r}, actual: missing",
                    )

    def test_injected_exit_preserves_nonzero_status(self) -> None:
        for script in self._discover_scripts():
            rel = self._relative(script)
            # The guard installs its EXIT trap only after its environment
            # validation, so the injected 'exit 3' is unreachable unless the
            # guard is allowed to reach the trap line. Run its copy with a
            # stubbed environment; other scripts keep the default one.
            stub = script.name == "pre-coordinator-guard.sh"
            for label, shell in self._shell_legs():
                with self.subTest(script=rel, shell=label):
                    # Call the injector inside the subTest so an unhardened
                    # script records a subTest failure per leg instead of
                    # aborting the whole test.
                    injected = self._insert_after_trap(script, rel, "exit 3\n")
                    result = self._run_script_copy(
                        script, injected, label, shell, stub_guard_env=stub
                    )
                    if result is None:
                        # bash3.2 unavailable and not required; leg skipped.
                        continue
                    self.assertEqual(
                        3,
                        result.returncode,
                        f"expected returncode 3 for {rel} under {label} "
                        f"(injected 'exit 3'), "
                        f"actual: returncode={result.returncode}, "
                        f"stderr={result.stderr.decode(errors='replace')}",
                    )

    def test_injected_syntax_error_exits_nonzero(self) -> None:
        # Bash 3.2 invokes the EXIT trap with status 0 for parse-time
        # syntax errors, so the $?-preserving cleanup() cannot recover it
        # (reproduced on bash 3.2.57, tracked in issue #959): a bash3.2
        # leg here would assert nothing behavioral and only exercise the
        # missing-binary contract, which test_scripts_parse_under_both_
        # shells already covers (issue #1033, following PR #1031 review
        # finding N3). This test therefore runs only the required bash
        # leg.
        shell = host_tool.require_host_binary("bash")
        for script in self._discover_scripts():
            rel = self._relative(script)
            with self.subTest(script=rel, shell="bash"):
                # Like the injection test, the guard needs the stub to
                # pass its pre-trap environment validation; otherwise it
                # exits 1 before the injected line and stderr carries no
                # syntax error.
                stub = script.name == "pre-coordinator-guard.sh"
                broken = self._insert_after_trap(script, rel, "}\n")
                if self._is_bash_3_2(shell):
                    # A PATH override can resolve bash to bash 3.2 when a
                    # bash32 bin directory shadows the system bash. Same
                    # residual as the dropped bash3.2 leg: bash 3.2
                    # invokes the EXIT trap with status 0 for parse-time
                    # syntax errors; the $?-preserving cleanup() cannot
                    # recover it (reproduced on bash 3.2.57). Tracked in
                    # #959.
                    continue
                result = self._run_script_copy(
                    script, broken, "bash", shell, stub_guard_env=stub
                )
                assert result is not None, "required bash leg must not skip"
                stderr = result.stderr.decode(errors="replace")
                self.assertNotEqual(
                    0,
                    result.returncode,
                    f"expected non-zero returncode for {rel} under "
                    f"bash (injected syntax error), "
                    f"actual: returncode={result.returncode}, "
                    f"stderr={stderr}",
                )
                self.assertIn(
                    "syntax error",
                    stderr,
                    f"expected 'syntax error' in stderr for {rel} "
                    f"under bash, actual: stderr={stderr!r}",
                )

    def test_scripts_parse_under_both_shells(self) -> None:
        for script in self._discover_scripts():
            rel = self._relative(script)
            for label, shell in self._shell_legs():
                with self.subTest(script=rel, shell=label):
                    shell = self._shell_or_skip(label, shell)
                    if shell is None:
                        continue
                    try:
                        result = subprocess.run(
                            [shell, "-n", str(script)],
                            capture_output=True,
                            timeout=60,
                            check=False,
                        )
                    except subprocess.TimeoutExpired:
                        raise AssertionError(
                            f"expected {rel} under {label} ({shell}) "
                            f"to parse within the 60s timeout, "
                            f"actual: timed out"
                        ) from None
                    self.assertEqual(
                        0,
                        result.returncode,
                        f"expected returncode 0 for {rel} under {label} "
                        f"(parse-only, 'bash -n'), "
                        f"actual: returncode={result.returncode}, "
                        f"stderr={result.stderr.decode(errors='replace')}",
                    )


if __name__ == "__main__":
    unittest.main()
