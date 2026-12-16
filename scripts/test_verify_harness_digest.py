"""Tests for the coordinator harness digest verifier (issue #367)."""

from __future__ import annotations

import contextlib
import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

if __package__:
    from scripts import verify_harness_digest as checker
else:
    import verify_harness_digest as checker

CONFIG_NO_COORDINATOR = """\
version: "1"
agents:
    - name: code
      runtime: pi
      model: sonnet
      source: harness/code.yaml
    - name: retro
      runtime: pi
      model: google-vertex/gemini-3.8-flash
      source: harness/retro.yaml
"""

CONFIG_WITH_COORDINATOR_NO_PIN = (
    CONFIG_NO_COORDINATOR
    + """\
    - name: protobot-coordinator
      runtime: pi
      model: google-vertex/gemini-3.8-flash
      source: harness/protobot-coordinator.yaml
"""
)


def _config_with_pin(pin: str) -> str:
    return (
        CONFIG_NO_COORDINATOR
        + f"""\
    - name: protobot-coordinator
      runtime: pi
      model: google-vertex/gemini-3.8-flash
      source: harness/protobot-coordinator.yaml
      harness_digest: "{pin}"
inference:
    project: example
"""
    )


class ReadAgentFieldTests(unittest.TestCase):
    def test_reads_an_existing_entrys_field(self) -> None:
        """A field on a named entry is returned."""
        self.assertEqual(
            checker.read_agent_field(CONFIG_NO_COORDINATOR, "code", "source"),
            "harness/code.yaml",
        )

    def test_reads_name_field_on_existing_entry(self) -> None:
        """Querying field='name' returns the agent name if registered."""
        self.assertEqual(
            checker.read_agent_field(CONFIG_NO_COORDINATOR, "code", "name"),
            "code",
        )
        self.assertIsNone(
            checker.read_agent_field(
                CONFIG_NO_COORDINATOR, "protobot-coordinator", "name"
            )
        )

    def test_has_agent_predicate(self) -> None:
        """has_agent returns True for registered agents and False otherwise."""
        self.assertTrue(checker.has_agent(CONFIG_NO_COORDINATOR, "code"))
        self.assertTrue(checker.has_agent(CONFIG_NO_COORDINATOR, "retro"))
        self.assertFalse(
            checker.has_agent(CONFIG_NO_COORDINATOR, "protobot-coordinator")
        )
        self.assertTrue(
            checker.has_agent(CONFIG_WITH_COORDINATOR_NO_PIN, "protobot-coordinator")
        )

    def test_reads_field_with_inline_comment(self) -> None:
        """An inline comment after a quoted or unquoted value is ignored."""
        config = """\
version: "1"
agents:
    - name: protobot-coordinator
      harness_digest: "sha256:1234" # recorded digest pin
      source: harness/coordinator.yaml # path to harness
"""
        self.assertEqual(
            checker.read_agent_field(config, "protobot-coordinator", "harness_digest"),
            "sha256:1234",
        )
        self.assertEqual(
            checker.read_agent_field(config, "protobot-coordinator", "source"),
            "harness/coordinator.yaml",
        )

    def test_unparseable_harness_digest_raises_error(self) -> None:
        """An unparseable harness_digest key raises HarnessDigestError to fail closed."""
        malformed = """\
version: "1"
agents:
    - name: protobot-coordinator
      harness_digest:
        sha256: nested_map
"""
        with self.assertRaises(checker.HarnessDigestError):
            checker.read_agent_field(
                malformed, "protobot-coordinator", "harness_digest"
            )

    def test_block_scalar_harness_digest_raises_error(self) -> None:
        """A block scalar indicator (``|``) as the inline value is malformed."""
        config = (
            CONFIG_NO_COORDINATOR
            + "    - name: protobot-coordinator\n"
            + "      harness_digest: |\n"
            + "      source: harness/coordinator.yaml\n"
        )
        with self.assertRaises(checker.HarnessDigestError):
            checker.read_agent_field(config, "protobot-coordinator", "harness_digest")

    def test_multi_token_harness_digest_raises_error(self) -> None:
        """A multi-token value (e.g. a stale pin followed by a stray word) is malformed."""
        config = (
            CONFIG_NO_COORDINATOR
            + "    - name: protobot-coordinator\n"
            + "      harness_digest: stale pin\n"
            + "      source: harness/coordinator.yaml\n"
        )
        with self.assertRaises(checker.HarnessDigestError):
            checker.read_agent_field(config, "protobot-coordinator", "harness_digest")

    def test_missing_entry_returns_none(self) -> None:
        """A name with no matching entry returns None."""
        self.assertIsNone(
            checker.read_agent_field(
                CONFIG_NO_COORDINATOR, "protobot-coordinator", "source"
            )
        )

    def test_missing_field_on_existing_entry_returns_none(self) -> None:
        """An existing entry without the requested field returns None."""
        self.assertIsNone(
            checker.read_agent_field(
                CONFIG_WITH_COORDINATOR_NO_PIN, "protobot-coordinator", "harness_digest"
            )
        )

    def test_no_agents_key_returns_none(self) -> None:
        """A config with no top-level agents: key returns None."""
        self.assertIsNone(checker.read_agent_field('version: "1"\n', "code", "source"))

    def test_field_after_a_different_entry_is_not_matched(self) -> None:
        """A field value does not leak from one list item into the next."""
        config = CONFIG_NO_COORDINATOR + (
            "    - name: protobot-coordinator\n      runtime: pi\n"
        )
        self.assertIsNone(
            checker.read_agent_field(config, "protobot-coordinator", "source")
        )


class ComputeHarnessDigestTests(unittest.TestCase):
    def setUp(self) -> None:
        """Create an isolated repository root with a small harness file set."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        (self.root / ".fullsend" / "harness").mkdir(parents=True)
        (self.root / ".fullsend" / "scripts").mkdir(parents=True)
        self.harness_yaml = (
            self.root / ".fullsend" / "harness" / "protobot-coordinator.yaml"
        )
        self.harness_yaml.write_text("role: retro\n", encoding="utf-8")
        self.pre_script = (
            self.root / ".fullsend" / "scripts" / "pre-protobot-coordinator.sh"
        )
        self.pre_script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
        self.relative_paths = [
            ".fullsend/harness/protobot-coordinator.yaml",
            ".fullsend/scripts/pre-protobot-coordinator.sh",
        ]

    def test_digest_is_sha256_prefixed(self) -> None:
        """The aggregate digest is formatted sha256:<64 lowercase hex characters>."""
        digest = checker.compute_harness_digest(self.root, self.relative_paths)
        self.assertTrue(digest.startswith("sha256:"))
        hex_part = digest[len("sha256:") :]
        self.assertEqual(len(hex_part), 64)
        int(hex_part, 16)  # raises ValueError if not hex

    def test_digest_is_deterministic(self) -> None:
        """Computing the digest twice over the same files gives the same result."""
        first = checker.compute_harness_digest(self.root, self.relative_paths)
        second = checker.compute_harness_digest(self.root, self.relative_paths)
        self.assertEqual(first, second)

    def test_digest_accepts_sequence(self) -> None:
        """compute_harness_digest accepts any Sequence[str], not only lists."""
        as_list = checker.compute_harness_digest(self.root, self.relative_paths)
        as_tuple = checker.compute_harness_digest(self.root, tuple(self.relative_paths))
        self.assertEqual(as_list, as_tuple)

    def test_digest_changes_when_a_file_changes(self) -> None:
        """Editing one harness file changes the aggregate digest."""
        before = checker.compute_harness_digest(self.root, self.relative_paths)
        self.pre_script.write_text(
            "#!/usr/bin/env bash\necho changed\n", encoding="utf-8"
        )
        after = checker.compute_harness_digest(self.root, self.relative_paths)
        self.assertNotEqual(before, after)

    def test_digest_depends_on_file_order(self) -> None:
        """Swapping the file order changes the digest (order is part of the input)."""
        forward = checker.compute_harness_digest(self.root, self.relative_paths)
        backward = checker.compute_harness_digest(
            self.root, list(reversed(self.relative_paths))
        )
        self.assertNotEqual(forward, backward)

    def test_missing_file_raises(self) -> None:
        """A missing harness file raises HarnessDigestError naming the path."""
        with self.assertRaises(checker.HarnessDigestError) as context:
            checker.compute_harness_digest(
                self.root,
                [
                    *self.relative_paths,
                    ".fullsend/scripts/post-protobot-coordinator.sh",
                ],
            )
        self.assertIn("post-protobot-coordinator.sh", str(context.exception))


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        """Create an isolated repository root, config file, and harness files."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        (self.root / ".fullsend" / "harness").mkdir(parents=True)
        (self.root / ".fullsend" / "scripts").mkdir(parents=True)
        self.harness_yaml = (
            self.root / ".fullsend" / "harness" / "protobot-coordinator.yaml"
        )
        self.harness_yaml.write_text("role: retro\n", encoding="utf-8")
        self.config_path = self.root / ".fullsend" / "config.yaml"
        self.relative_paths = [".fullsend/harness/protobot-coordinator.yaml"]

    def _run(self, *extra_args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = checker.main(
                [
                    "--config",
                    str(self.config_path),
                    "--repo-root",
                    str(self.root),
                    "--agent-name",
                    "protobot-coordinator",
                    *extra_args,
                    *self.relative_paths,
                ]
            )
        return status, out.getvalue()

    def test_no_coordinator_agent_is_a_no_op(self) -> None:
        """An unregistered agent (issue #366 not yet merged) is NO_AGENT, exit 0."""
        self.config_path.write_text(CONFIG_NO_COORDINATOR, encoding="utf-8")
        status, output = self._run()
        self.assertEqual(status, 0)
        self.assertIn("NO_AGENT", output)

    def test_registered_agent_with_no_pin_is_a_no_op(self) -> None:
        """A registered agent with no harness_digest field is NO_PIN, exit 0."""
        self.config_path.write_text(CONFIG_WITH_COORDINATOR_NO_PIN, encoding="utf-8")
        status, output = self._run()
        self.assertEqual(status, 0)
        self.assertIn("NO_PIN", output)

    def test_registered_agent_with_no_pin_and_missing_harness_file_is_a_no_op(
        self,
    ) -> None:
        """An unpinned agent with a missing harness file is still NO_PIN, exit 0."""
        self.config_path.write_text(CONFIG_WITH_COORDINATOR_NO_PIN, encoding="utf-8")
        self.relative_paths.append(".fullsend/scripts/post-protobot-coordinator.sh")
        status, output = self._run()
        self.assertEqual(status, 0)
        self.assertIn("NO_PIN", output)

    def test_matching_pin_passes(self) -> None:
        """A pin that matches the computed digest is MATCH, exit 0."""
        pin = checker.compute_harness_digest(self.root, self.relative_paths)
        self.config_path.write_text(_config_with_pin(pin), encoding="utf-8")
        status, output = self._run()
        self.assertEqual(status, 0)
        self.assertIn("MATCH", output)

    def test_mismatched_pin_fails_closed(self) -> None:
        """A pin that does not match the computed digest is MISMATCH, exit 1."""
        wrong_pin = "sha256:" + "0" * 64
        self.config_path.write_text(_config_with_pin(wrong_pin), encoding="utf-8")
        status, output = self._run()
        self.assertEqual(status, 1)
        self.assertIn("MISMATCH", output)

    def test_pin_with_missing_file_fails_closed(self) -> None:
        """A pin plus an absent harness file is MISSING_FILE, exit 1."""
        pin = "sha256:" + "a" * 64
        self.config_path.write_text(_config_with_pin(pin), encoding="utf-8")
        self.relative_paths.append(".fullsend/scripts/post-protobot-coordinator.sh")
        status, output = self._run()
        self.assertEqual(status, 1)
        self.assertIn("MISSING_FILE", output)

    def test_unparseable_pin_fails_closed_in_main(self) -> None:
        """An unparseable harness_digest key in config causes main() to exit 1."""
        malformed_config = """\
version: "1"
agents:
    - name: protobot-coordinator
      harness_digest:
        invalid: block
"""
        self.config_path.write_text(malformed_config, encoding="utf-8")
        status, output = self._run()
        self.assertEqual(status, 1)
        self.assertIn("ERROR:", output)

    def test_update_flag_replaces_mismatched_pin_and_preserves_comments(self) -> None:
        """``--update`` rewrites a stale pin and keeps surrounding comments."""
        config_before = (
            CONFIG_NO_COORDINATOR
            + "    - name: protobot-coordinator\n"
            + "      # Coordinator harness pin\n"
            + '      harness_digest: "sha256:'
            + "0" * 64
            + '" # inline comment\n'
        )
        self.config_path.write_text(config_before, encoding="utf-8")
        computed = checker.compute_harness_digest(self.root, self.relative_paths)

        status, output = self._run("--update")

        self.assertEqual(status, 0)
        self.assertIn(f"UPDATED:sha256:{'0' * 64}:{computed}", output)
        updated_text = self.config_path.read_text(encoding="utf-8")
        self.assertIn("# Coordinator harness pin", updated_text)
        self.assertIn(f'harness_digest: "{computed}" # inline comment', updated_text)

        verify_status, verify_output = self._run()
        self.assertEqual(verify_status, 0)
        self.assertIn("MATCH", verify_output)

    def test_update_flag_when_already_matching_prints_match(self) -> None:
        """``--update`` against an up-to-date pin is a no-op that prints MATCH."""
        pin = checker.compute_harness_digest(self.root, self.relative_paths)
        config_text = _config_with_pin(pin)
        self.config_path.write_text(config_text, encoding="utf-8")

        status, output = self._run("--update")

        self.assertEqual(status, 0)
        self.assertIn("MATCH", output)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), config_text)

    def test_update_flag_inserts_a_missing_pin(self) -> None:
        """``--update`` against a registered agent with no pin inserts one."""
        self.config_path.write_text(CONFIG_WITH_COORDINATOR_NO_PIN, encoding="utf-8")
        computed = checker.compute_harness_digest(self.root, self.relative_paths)

        status, output = self._run("--update")

        self.assertEqual(status, 0)
        self.assertIn(f"UPDATED:{checker._NO_PIN_PLACEHOLDER}:{computed}", output)

        verify_status, verify_output = self._run()
        self.assertEqual(verify_status, 0)
        self.assertIn("MATCH", verify_output)

    def test_update_flag_does_not_affect_no_agent(self) -> None:
        """``--update`` against an unregistered agent still prints NO_AGENT."""
        config_text = CONFIG_NO_COORDINATOR
        self.config_path.write_text(config_text, encoding="utf-8")

        status, output = self._run("--update")

        self.assertEqual(status, 0)
        self.assertIn("NO_AGENT", output)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), config_text)

    def test_update_flag_does_not_affect_missing_file(self) -> None:
        """``--update`` makes no write when a harness file is missing."""
        pin = "sha256:" + "a" * 64
        config_text = _config_with_pin(pin)
        self.config_path.write_text(config_text, encoding="utf-8")
        self.relative_paths.append(".fullsend/scripts/post-protobot-coordinator.sh")

        status, output = self._run("--update")

        self.assertEqual(status, 1)
        self.assertIn("MISSING_FILE", output)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), config_text)

    def test_update_flag_does_not_affect_unparseable_pin(self) -> None:
        """``--update`` leaves an unparseable existing pin failing closed."""
        malformed_config = """\
version: "1"
agents:
    - name: protobot-coordinator
      harness_digest:
        invalid: block
"""
        self.config_path.write_text(malformed_config, encoding="utf-8")

        status, output = self._run("--update")

        self.assertEqual(status, 1)
        self.assertIn("ERROR:", output)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), malformed_config)

    def test_update_flag_refuses_block_scalar_pin(self) -> None:
        """``--update`` refuses a block scalar pin instead of writing invalid YAML."""
        malformed_config = (
            CONFIG_NO_COORDINATOR
            + "    - name: protobot-coordinator\n"
            + "      harness_digest: |\n"
            + "      source: harness/coordinator.yaml\n"
        )
        self.config_path.write_text(malformed_config, encoding="utf-8")

        status, output = self._run("--update")

        self.assertEqual(status, 1)
        self.assertIn("ERROR:", output)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), malformed_config)

    def test_update_flag_refuses_multi_token_pin(self) -> None:
        """``--update`` refuses a multi-token pin instead of leaving a stray suffix.

        Before the fix, ``--update`` replaced only the first token of a
        value like ``stale pin``, leaving the trailing `` pin`` behind so
        the next verify (and the next ``--update``) kept printing MISMATCH
        forever.
        """
        malformed_config = (
            CONFIG_NO_COORDINATOR
            + "    - name: protobot-coordinator\n"
            + "      harness_digest: stale pin\n"
            + "      source: harness/coordinator.yaml\n"
        )
        self.config_path.write_text(malformed_config, encoding="utf-8")

        status, output = self._run("--update")

        self.assertEqual(status, 1)
        self.assertIn("ERROR:", output)
        self.assertEqual(self.config_path.read_text(encoding="utf-8"), malformed_config)


class DefaultArgumentsTests(unittest.TestCase):
    """``main`` defaults to verifying ProtoBot's own coordinator harness.

    Issue #1155: ``--config``, ``--repo-root``, ``--agent-name``, and
    ``relative_paths`` all have defaults matching
    ``.fullsend/config.yaml``'s registered ``protobot-coordinator`` agent
    and its four standard harness files, so a bare invocation (or
    ``--update`` alone) works from the repository root with no flags.
    """

    def setUp(self) -> None:
        """Build a repo-root-shaped tree and chdir into it for a bare invocation."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        (self.root / ".fullsend" / "harness").mkdir(parents=True)
        (self.root / ".fullsend" / "agents").mkdir(parents=True)
        (self.root / ".fullsend" / "scripts").mkdir(parents=True)
        for relative_path in checker.DEFAULT_COORDINATOR_PATHS:
            (self.root / relative_path).write_text(
                f"content of {relative_path}\n", encoding="utf-8"
            )
        self.config_path = self.root / ".fullsend" / "config.yaml"
        self.config_path.write_text(CONFIG_WITH_COORDINATOR_NO_PIN, encoding="utf-8")

        previous_cwd = Path.cwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous_cwd)

        # ``_DEFAULT_CONFIG_PATH`` and ``_DEFAULT_REPO_ROOT`` now anchor to
        # this script's own on-disk location (issue #1177), not the
        # caller's working directory, so the ``os.chdir`` above no longer
        # redirects a bare invocation into this fixture's tree. Patch the
        # module-level defaults directly so "bare invocation" tests below
        # still exercise this isolated fixture instead of the real
        # repository's ``.fullsend/config.yaml`` and harness files.
        self.enterContext(
            mock.patch.object(checker, "_DEFAULT_CONFIG_PATH", self.config_path)
        )
        self.enterContext(mock.patch.object(checker, "_DEFAULT_REPO_ROOT", self.root))

    def _run(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            status = checker.main(list(args))
        return status, out.getvalue()

    def test_bare_invocation_verifies_coordinator_harness(self) -> None:
        """``main([])`` defaults to the registered coordinator harness."""
        computed = checker.compute_harness_digest(
            self.root, checker.DEFAULT_COORDINATOR_PATHS
        )
        self.config_path.write_text(_config_with_pin(computed), encoding="utf-8")

        status, output = self._run()

        self.assertEqual(status, 0)
        self.assertIn("MATCH", output)

    def test_bare_invocation_with_update_repins_coordinator_harness(self) -> None:
        """``main(["--update"])`` re-pins the coordinator harness by default."""
        status, output = self._run("--update")

        self.assertEqual(status, 0)
        self.assertIn(f"UPDATED:{checker._NO_PIN_PLACEHOLDER}:", output)

        verify_status, verify_output = self._run()
        self.assertEqual(verify_status, 0)
        self.assertIn("MATCH", verify_output)

    def test_explicit_arguments_override_defaults(self) -> None:
        """Explicit flags and positional paths still take precedence over defaults.

        Gives ``custom-agent`` a real ``harness_digest`` pin computed over
        ``other_root``/``custom/harness.yaml`` and asserts ``MATCH``. A
        pinless fixture here would let ``main`` short-circuit on
        ``NO_PIN`` before ever evaluating ``--repo-root`` or the
        positional path, so the assertion would pass even if those
        arguments were silently discarded in favor of the defaults
        (issue #1177).
        """
        other_root = self.root / "other"
        other_harness = other_root / "custom" / "harness.yaml"
        other_harness.parent.mkdir(parents=True)
        other_harness.write_text("custom harness\n", encoding="utf-8")

        computed = checker.compute_harness_digest(other_root, ["custom/harness.yaml"])
        other_config = other_root / "config.yaml"
        other_config.write_text(
            'version: "1"\nagents:\n    - name: custom-agent\n'
            "      source: harness/custom.yaml\n"
            f'      harness_digest: "{computed}"\n',
            encoding="utf-8",
        )

        status, output = self._run(
            "--config",
            str(other_config),
            "--repo-root",
            str(other_root),
            "--agent-name",
            "custom-agent",
            "custom/harness.yaml",
        )

        self.assertEqual(status, 0)
        self.assertIn("MATCH", output)

    def test_non_default_agent_requires_explicit_paths(self) -> None:
        """Omitting positional paths with a non-coordinator agent is an error.

        ``--agent-name`` and ``relative_paths`` must not couple to each
        other's defaults (issue #1177): naming a different agent without
        positional paths must not silently fall back to
        ``DEFAULT_COORDINATOR_PATHS`` and compute the coordinator's
        digest under that agent's name.
        """
        out = io.StringIO()
        with (
            self.assertRaises(SystemExit) as raised,
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            checker.main(["--agent-name", "custom-agent"])

        self.assertEqual(raised.exception.code, 2)
        self.assertIn(
            "relative_paths required when --agent-name is not", out.getvalue()
        )


class UpdateAgentHarnessDigestTests(unittest.TestCase):
    """Unit tests for ``update_agent_harness_digest`` in isolation from ``main``."""

    def setUp(self) -> None:
        """Create an isolated config file containing several agent entries."""
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.config_path = Path(temporary_directory.name) / "config.yaml"

    def test_replaces_an_existing_pin_in_place(self) -> None:
        """An existing pin is replaced, and the prior value is returned."""
        self.config_path.write_text(
            _config_with_pin("sha256:" + "0" * 64), encoding="utf-8"
        )
        new_digest = "sha256:" + "1" * 64

        previous = checker.update_agent_harness_digest(
            self.config_path, "protobot-coordinator", new_digest
        )

        self.assertEqual(previous, "sha256:" + "0" * 64)
        updated_text = self.config_path.read_text(encoding="utf-8")
        self.assertIn(f'harness_digest: "{new_digest}"', updated_text)
        self.assertNotIn("0" * 64, updated_text)

    def test_inserts_a_pin_when_absent_and_returns_none(self) -> None:
        """A registered agent with no existing pin gets one appended; returns None."""
        self.config_path.write_text(CONFIG_WITH_COORDINATOR_NO_PIN, encoding="utf-8")
        new_digest = "sha256:" + "2" * 64

        previous = checker.update_agent_harness_digest(
            self.config_path, "protobot-coordinator", new_digest
        )

        self.assertIsNone(previous)
        updated_text = self.config_path.read_text(encoding="utf-8")
        self.assertIn(f'harness_digest: "{new_digest}"', updated_text)
        self.assertTrue(checker.has_agent(updated_text, "protobot-coordinator"))

    def test_other_agent_entries_are_left_untouched(self) -> None:
        """Updating one agent's pin does not alter sibling entries' fields."""
        self.config_path.write_text(
            _config_with_pin("sha256:" + "0" * 64), encoding="utf-8"
        )
        checker.update_agent_harness_digest(
            self.config_path, "protobot-coordinator", "sha256:" + "3" * 64
        )

        updated_text = self.config_path.read_text(encoding="utf-8")
        self.assertEqual(
            checker.read_agent_field(updated_text, "code", "source"),
            "harness/code.yaml",
        )
        self.assertEqual(
            checker.read_agent_field(updated_text, "retro", "source"),
            "harness/retro.yaml",
        )

    def test_unregistered_agent_raises(self) -> None:
        """Updating an agent absent from the config raises HarnessDigestError."""
        self.config_path.write_text(CONFIG_NO_COORDINATOR, encoding="utf-8")
        with self.assertRaises(checker.HarnessDigestError):
            checker.update_agent_harness_digest(
                self.config_path, "protobot-coordinator", "sha256:" + "4" * 64
            )

    def test_preserves_file_without_trailing_newline(self) -> None:
        """A config file with no trailing newline keeps that property after update."""
        config_text = _config_with_pin("sha256:" + "0" * 64).rstrip("\n")
        self.config_path.write_text(config_text, encoding="utf-8")

        checker.update_agent_harness_digest(
            self.config_path, "protobot-coordinator", "sha256:" + "5" * 64
        )

        self.assertFalse(self.config_path.read_text(encoding="utf-8").endswith("\n"))

    def test_inserts_pin_before_following_agent_entry(self) -> None:
        """A missing pin is inserted before a following sibling agent entry."""
        config_text = """\
version: "1"
agents:
    - name: protobot-coordinator
      runtime: pi
      model: google-vertex/gemini-3.8-flash
      source: harness/protobot-coordinator.yaml
    - name: reviewer
      runtime: pi
      model: sonnet
      source: harness/reviewer.yaml
"""
        self.config_path.write_text(config_text, encoding="utf-8")
        new_digest = "sha256:" + "6" * 64

        previous = checker.update_agent_harness_digest(
            self.config_path, "protobot-coordinator", new_digest
        )

        self.assertIsNone(previous)
        updated_text = self.config_path.read_text(encoding="utf-8")
        self.assertIn(f'harness_digest: "{new_digest}"', updated_text)
        self.assertEqual(
            checker.read_agent_field(
                updated_text, "protobot-coordinator", "harness_digest"
            ),
            new_digest,
        )
        self.assertEqual(
            checker.read_agent_field(updated_text, "reviewer", "source"),
            "harness/reviewer.yaml",
        )
        self.assertIsNone(
            checker.read_agent_field(updated_text, "reviewer", "harness_digest")
        )
        lines = updated_text.splitlines()
        coord_idx = lines.index("    - name: protobot-coordinator")
        reviewer_idx = lines.index("    - name: reviewer")
        digest_idx = lines.index(f'      harness_digest: "{new_digest}"')
        self.assertLess(coord_idx, digest_idx)
        self.assertLess(digest_idx, reviewer_idx)

    def test_replaces_an_unquoted_pin_preserving_unquoted_style(self) -> None:
        """An unquoted pin is replaced with an unquoted value."""
        old_digest = "sha256:" + "0" * 64
        config_text = f"""\
version: "1"
agents:
    - name: protobot-coordinator
      runtime: pi
      model: google-vertex/gemini-3.8-flash
      source: harness/protobot-coordinator.yaml
      harness_digest: {old_digest}
"""
        self.config_path.write_text(config_text, encoding="utf-8")
        new_digest = "sha256:" + "1" * 64

        previous = checker.update_agent_harness_digest(
            self.config_path, "protobot-coordinator", new_digest
        )

        self.assertEqual(previous, old_digest)
        updated_text = self.config_path.read_text(encoding="utf-8")
        self.assertIn(f"harness_digest: {new_digest}\n", updated_text)
        self.assertNotIn(f'"{new_digest}"', updated_text)

    def test_update_leaves_no_temporary_files_in_config_directory(self) -> None:
        """Atomic write cleans up temporary files in the config directory."""
        self.config_path.write_text(CONFIG_WITH_COORDINATOR_NO_PIN, encoding="utf-8")
        checker.update_agent_harness_digest(
            self.config_path, "protobot-coordinator", "sha256:" + "0" * 64
        )
        parent_files = [f.name for f in self.config_path.parent.iterdir()]
        self.assertEqual(parent_files, [self.config_path.name])


class RealCoordinatorHarnessDigestTests(unittest.TestCase):
    """Live checks against the checked-in protobot-coordinator harness files.

    Unlike ``ComputeHarnessDigestTests`` and ``MainTests``, which exercise
    synthetic fixtures in a temporary directory, these tests read the real
    ``.fullsend/config.yaml`` pin and the four checked-in coordinator
    harness files, closing the blind spot noted in issue #962: a stale pin
    previously passed every pre-commit hook and CI gate check, only
    failing closed at coordinator runtime.
    """

    REPO_ROOT = Path(__file__).resolve().parent.parent
    CONFIG_PATH = REPO_ROOT / ".fullsend" / "config.yaml"
    HARNESS_FILES = (
        ".fullsend/harness/protobot-coordinator.yaml",
        ".fullsend/agents/protobot-coordinator.md",
        ".fullsend/scripts/pre-protobot-coordinator.sh",
        ".fullsend/scripts/post-protobot-coordinator.sh",
    )

    def _recorded_pin(self) -> str:
        """Return the recorded ``harness_digest`` pin, failing if absent."""
        config_text = self.CONFIG_PATH.read_text(encoding="utf-8")
        pin = checker.read_agent_field(
            config_text, "protobot-coordinator", "harness_digest"
        )
        self.assertIsNotNone(
            pin,
            f"protobot-coordinator must define harness_digest in {self.CONFIG_PATH}",
        )
        assert pin is not None  # narrowed by assertIsNotNone above
        return pin

    def test_real_coordinator_harness_digest_matches_pin(self) -> None:
        """Assert checked-in coordinator harness files match .fullsend/config.yaml."""
        recorded_pin = self._recorded_pin()
        computed_digest = checker.compute_harness_digest(
            self.REPO_ROOT, self.HARNESS_FILES
        )
        self.assertEqual(
            recorded_pin,
            computed_digest,
            "Committed coordinator harness files do not match pin in "
            f"{self.CONFIG_PATH}. Update harness_digest if harness files "
            "were intentionally modified.",
        )

    def test_tampering_a_harness_file_produces_a_mismatch(self) -> None:
        """Modifying a checked-in harness file's content changes its digest.

        Copies the real harness files into an isolated directory so the
        checked-in files on disk are never modified, then tampers with
        each copy in turn to confirm the digest is sensitive to content,
        not only to the recorded pin value.
        """
        recorded_pin = self._recorded_pin()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            for relative_path in self.HARNESS_FILES:
                source = self.REPO_ROOT / relative_path
                destination = tmp_root / relative_path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(source.read_bytes())

            baseline_digest = checker.compute_harness_digest(
                tmp_root, self.HARNESS_FILES
            )
            self.assertEqual(recorded_pin, baseline_digest)

            for relative_path in self.HARNESS_FILES:
                tampered_path = tmp_root / relative_path
                original_bytes = tampered_path.read_bytes()
                tampered_path.write_bytes(original_bytes + b"\n# tampered\n")
                tampered_digest = checker.compute_harness_digest(
                    tmp_root, self.HARNESS_FILES
                )
                self.assertNotEqual(
                    recorded_pin,
                    tampered_digest,
                    f"Tampering with {relative_path} did not change the digest",
                )
                tampered_path.write_bytes(original_bytes)

    def test_update_against_real_coordinator_config_and_harness(self) -> None:
        """Assert --update round-trips against a copy of .fullsend/config.yaml."""
        recorded_pin = self._recorded_pin()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_config = Path(tmp) / "config.yaml"
            original_bytes = self.CONFIG_PATH.read_bytes()
            tmp_config.write_bytes(original_bytes)

            out_match = io.StringIO()
            with (
                contextlib.redirect_stdout(out_match),
                contextlib.redirect_stderr(out_match),
            ):
                status = checker.main(
                    [
                        "--config",
                        str(tmp_config),
                        "--repo-root",
                        str(self.REPO_ROOT),
                        "--agent-name",
                        "protobot-coordinator",
                        "--update",
                        *self.HARNESS_FILES,
                    ]
                )
            self.assertEqual(status, 0)
            self.assertIn("MATCH", out_match.getvalue())
            self.assertEqual(tmp_config.read_bytes(), original_bytes)

            stale_pin = "sha256:" + "0" * 64
            tampered_text = original_bytes.decode("utf-8").replace(
                recorded_pin, stale_pin
            )
            self.assertIn(stale_pin, tampered_text)
            tmp_config.write_text(tampered_text, encoding="utf-8")

            out_update = io.StringIO()
            with (
                contextlib.redirect_stdout(out_update),
                contextlib.redirect_stderr(out_update),
            ):
                status_update = checker.main(
                    [
                        "--config",
                        str(tmp_config),
                        "--repo-root",
                        str(self.REPO_ROOT),
                        "--agent-name",
                        "protobot-coordinator",
                        "--update",
                        *self.HARNESS_FILES,
                    ]
                )
            self.assertEqual(status_update, 0)
            self.assertIn(f"UPDATED:{stale_pin}:{recorded_pin}", out_update.getvalue())
            self.assertEqual(
                checker.read_agent_field(
                    tmp_config.read_text(encoding="utf-8"),
                    "protobot-coordinator",
                    "harness_digest",
                ),
                recorded_pin,
            )

            out_verify = io.StringIO()
            with (
                contextlib.redirect_stdout(out_verify),
                contextlib.redirect_stderr(out_verify),
            ):
                status_verify = checker.main(
                    [
                        "--config",
                        str(tmp_config),
                        "--repo-root",
                        str(self.REPO_ROOT),
                        "--agent-name",
                        "protobot-coordinator",
                        *self.HARNESS_FILES,
                    ]
                )
            self.assertEqual(status_verify, 0)
            self.assertIn("MATCH", out_verify.getvalue())

    def test_default_coordinator_paths_match_pre_script(self) -> None:
        """``DEFAULT_COORDINATOR_PATHS`` stays in parity with the pre-script.

        ``DEFAULT_COORDINATOR_PATHS`` in this module is an unlinked copy of
        the ``harness_files`` bash array in
        ``.fullsend/scripts/pre-protobot-coordinator.sh`` (issue #1177):
        nothing enforces that an addition or removal in one is mirrored in
        the other, so a future edit to just one silently desyncs the
        default paths this script verifies from the paths the coordinator
        preflight actually checks at runtime.
        """
        pre_script = (
            self.REPO_ROOT / ".fullsend" / "scripts" / "pre-protobot-coordinator.sh"
        )
        pre_script_text = pre_script.read_text(encoding="utf-8")

        array_match = re.search(r"harness_files=\((.*?)\)", pre_script_text, re.DOTALL)
        self.assertIsNotNone(
            array_match,
            f"could not find a harness_files=(...) array in {pre_script}",
        )
        assert array_match is not None  # narrowed by assertIsNotNone above
        pre_script_paths = tuple(re.findall(r'"([^"]+)"', array_match.group(1)))

        self.assertEqual(
            pre_script_paths,
            checker.DEFAULT_COORDINATOR_PATHS,
            f"{pre_script}'s harness_files array and "
            "checker.DEFAULT_COORDINATOR_PATHS have diverged; update both "
            "together.",
        )

    def test_default_paths_anchor_to_repository_root(self) -> None:
        """``_DEFAULT_CONFIG_PATH`` and ``_DEFAULT_REPO_ROOT`` anchor to repo root.

        Issue #1177: module-level defaults must anchor to this script's
        on-disk location rather than the caller's working directory, so
        invocations from outside the repository root still resolve ProtoBot's
        own config and harness files rather than failing with missing-file
        errors.
        """
        expected_repo_root = Path(checker.__file__).resolve().parent.parent
        self.assertEqual(checker._DEFAULT_REPO_ROOT, expected_repo_root)
        self.assertEqual(
            checker._DEFAULT_CONFIG_PATH,
            expected_repo_root / ".fullsend" / "config.yaml",
        )

        previous_cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    status = checker.main([])
                self.assertEqual(status, 0)
                self.assertIn("MATCH", out.getvalue())
            finally:
                os.chdir(previous_cwd)


if __name__ == "__main__":
    unittest.main()
