"""Unit tests for scripts/fake_gh_state.py (issue #1022).

Exercises the endpoint-table fake ``gh`` directly: rule matching
order, the per-rule response sequence, the shared ``counter_group``
primitive, and both failure-injection mechanisms (per-rule
``fail_env`` and the global ``FAKE_GH_FAIL`` / ``FAKE_GH_FAIL_ONCE``
flags). ``scripts/test_pre_coordinator_guard.py`` exercises the same
binary indirectly through the pre-script it covers.
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import fake_gh_state, host_tool
else:
    import fake_gh_state
    import host_tool

COVERS = ("scripts/fake_gh_state.py",)

HOST_TOOLS = ("python3",)


class FakeGhStateTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = Path(self._tmp.name)

        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        for tool in HOST_TOOLS:
            (bin_dir / tool).symlink_to(host_tool.require_host_binary(tool))
        self.gh = fake_gh_state.write(bin_dir)

        self.state_dir = tmp / "state"
        self.log = tmp / "gh.log"
        self.endpoints = tmp / "endpoints.json"

        self.env = {
            "PATH": str(bin_dir),
            "HOME": str(tmp),
            "FAKE_GH_STATE_DIR": str(self.state_dir),
            "FAKE_GH_LOG": str(self.log),
            "FAKE_GH_ENDPOINTS": str(self.endpoints),
        }

    def _run(self, *args: str, **extra: str | None) -> subprocess.CompletedProcess[str]:
        env = {
            key: value
            for key, value in {**self.env, **extra}.items()
            if value is not None
        }
        return subprocess.run(
            [str(self.gh), *args],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def _log(self) -> str:
        return self.log.read_text(encoding="utf-8") if self.log.exists() else ""


class WriteTests(FakeGhStateTestCase):
    def test_write_creates_executable_file(self) -> None:
        self.assertTrue(self.gh.is_file())
        self.assertEqual(self.gh.name, "gh")
        self.assertTrue(self.gh.stat().st_mode & 0o111)

    def test_write_honors_custom_name(self) -> None:
        other = fake_gh_state.write(self.gh.parent, name="gh-other")
        self.assertEqual(other.name, "gh-other")


class EndpointTableTests(FakeGhStateTestCase):
    def test_responses_mutually_exclusive_with_counter_group(self) -> None:
        table = fake_gh_state.EndpointTable()
        with self.assertRaises(ValueError):
            table.add("*", responses=["a"], counter_group="g")

    def test_overrides_requires_counter_group(self) -> None:
        table = fake_gh_state.EndpointTable()
        with self.assertRaises(ValueError):
            table.add("*", overrides={"1": "val"})

    def test_responses_cannot_be_empty(self) -> None:
        table = fake_gh_state.EndpointTable()
        with self.assertRaises(ValueError):
            table.add("*", responses=[])


class MatchingTests(FakeGhStateTestCase):
    def test_static_response_is_served(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("api repos/o/r/issues/1/labels", response="bug\n")
        table.write(self.endpoints)
        result = self._run("api", "repos/o/r/issues/1/labels")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "bug\n")

    def test_first_matching_rule_wins(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("api repos/o/r/issues/1*", response="generic")
        table.add("api repos/o/r/issues/1/labels", response="specific")
        table.write(self.endpoints)
        result = self._run("api", "repos/o/r/issues/1/labels")
        self.assertEqual(result.stdout, "generic")

    def test_jq_punctuation_matched_literally(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add(
            "api repos/o/r/pulls --jq [.[].head.ref] | sort?",
            response="matched\n",
        )
        table.write(self.endpoints)
        matched = self._run(
            "api", "repos/o/r/pulls", "--jq", "[.[].head.ref]", "|", "sort?"
        )
        self.assertEqual(matched.returncode, 0, matched.stderr)
        self.assertEqual(matched.stdout, "matched\n")
        mismatched = self._run("api", "repos/o/r/pulls", "--jq", "x", "|", "sort1")
        self.assertNotEqual(mismatched.returncode, 0)
        self.assertIn("unhandled invocation", mismatched.stderr)

    def test_unmatched_invocation_fails(self) -> None:
        fake_gh_state.EndpointTable().write(self.endpoints)
        result = self._run("api", "repos/o/r/unknown")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unhandled invocation", result.stderr)

    def test_invocation_is_logged_even_when_unmatched(self) -> None:
        fake_gh_state.EndpointTable().write(self.endpoints)
        self._run("api", "repos/o/r/unknown")
        self.assertIn("api repos/o/r/unknown", self._log())


class ResponseSequenceTests(FakeGhStateTestCase):
    def test_sequence_served_in_order_then_repeats_last(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("run list", responses=["queued\n", "in_progress\n"])
        table.write(self.endpoints)
        first = self._run("run", "list")
        second = self._run("run", "list")
        third = self._run("run", "list")
        self.assertEqual(first.stdout, "queued\n")
        self.assertEqual(second.stdout, "in_progress\n")
        self.assertEqual(third.stdout, "in_progress\n")

    def test_sequence_state_is_private_per_rule(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("a", responses=["a1", "a2"])
        table.add("b", responses=["b1", "b2"])
        table.write(self.endpoints)
        self.assertEqual(self._run("a").stdout, "a1")
        self.assertEqual(self._run("b").stdout, "b1")
        self.assertEqual(self._run("a").stdout, "a2")
        self.assertEqual(self._run("b").stdout, "b2")


class CounterGroupTests(FakeGhStateTestCase):
    def test_shared_counter_crosses_rules(self) -> None:
        # Models a run reported queued on the first poll of either
        # endpoint and in_progress on the second, regardless of which
        # endpoint is polled first.
        table = fake_gh_state.EndpointTable()
        table.add(
            "run list --status queued",
            response="",
            counter_group="runs",
            overrides={"1": "queued-run\n"},
        )
        table.add(
            "run list --status in_progress",
            response="",
            counter_group="runs",
            overrides={"2": "in-progress-run\n"},
        )
        table.write(self.endpoints)
        first = self._run("run", "list", "--status", "queued")
        second = self._run("run", "list", "--status", "in_progress")
        self.assertEqual(first.stdout, "queued-run\n")
        self.assertEqual(second.stdout, "in-progress-run\n")

    def test_counter_group_falls_back_to_response_without_override(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("run list", response="default\n", counter_group="runs", overrides={})
        table.write(self.endpoints)
        self.assertEqual(self._run("run", "list").stdout, "default\n")


class FailureInjectionTests(FakeGhStateTestCase):
    def test_fail_env_fails_only_matching_rule(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("a", response="ok-a", fail_env="FAIL_A")
        table.add("b", response="ok-b", fail_env="FAIL_B")
        table.write(self.endpoints)
        failed = self._run("a", FAIL_A="1")
        ok = self._run("b", FAIL_A="1")
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(ok.returncode, 0)
        self.assertEqual(ok.stdout, "ok-b")

    def test_fail_message_is_customizable(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("a", fail_env="FAIL_A", fail_message="custom failure")
        table.write(self.endpoints)
        result = self._run("a", FAIL_A="1")
        self.assertIn("custom failure", result.stderr)

    def test_fake_gh_fail_forces_every_command_to_fail(self) -> None:
        fake_gh_state.EndpointTable().write(self.endpoints)
        result = self._run("anything", FAKE_GH_FAIL="1")
        self.assertNotEqual(result.returncode, 0)

    def test_fake_gh_fail_once_fails_only_the_first_call(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("a", response="ok")
        table.write(self.endpoints)
        first = self._run("a", FAKE_GH_FAIL_ONCE="1")
        second = self._run("a", FAKE_GH_FAIL_ONCE="1")
        self.assertNotEqual(first.returncode, 0)
        self.assertEqual(second.returncode, 0)
        self.assertEqual(second.stdout, "ok")

    def test_fake_gh_fail_once_logs_the_failed_call(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("a", response="ok")
        table.write(self.endpoints)
        self._run("a", FAKE_GH_FAIL_ONCE="1")
        self._run("a", FAKE_GH_FAIL_ONCE="1")
        self.assertEqual(self._log().splitlines(), ["a", "a"])

    def test_fake_gh_fail_once_preexisting_marker_does_not_fail(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("a", response="ok")
        table.write(self.endpoints)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        marker = self.state_dir / "fail-once.consumed"
        marker.touch()
        result = self._run("a", FAKE_GH_FAIL_ONCE="1")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "ok")

    def test_missing_state_dir_exits_with_error(self) -> None:
        table = fake_gh_state.EndpointTable()
        table.add("a", response="ok")
        table.write(self.endpoints)
        result = self._run("a", FAKE_GH_STATE_DIR=None)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fake gh: FAKE_GH_STATE_DIR must be set", result.stderr)


if __name__ == "__main__":
    unittest.main()
