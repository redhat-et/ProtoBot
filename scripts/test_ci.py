#!/usr/bin/env python3
"""Unit tests for scripts/ci.py."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

if __package__:
    from scripts import ci
else:
    import ci


class CleanEnvTests(unittest.TestCase):
    def test_strips_ambient_ci_prefixes_and_event_variables(self) -> None:
        """clean_env drops CI flags, prefixes (GITHUB_, PRE_COMMIT_, BASELINE_, PROTOBOT_), and event-base keys."""
        ambient = {
            "CI": "true",
            "ZIZMOR_NO_ONLINE_AUDITS": "true",
            "GITHUB_BASE_SHA": "deadbeef",
            "GITHUB_EVENT_NAME": "pull_request",
            "PULL_REQUEST_BASE_SHA": "abc123",
            "MERGE_GROUP_BASE_SHA": "abc456",
            "PUSH_BEFORE_SHA": "feedface",
            "WORKFLOW_DISPATCH_BASE_SHA": "abc789",
            "PRE_COMMIT_HOME": "/tmp/cache",
            "BASELINE_RATCHET": "1",
            "PROTOBOT_TEST": "1",
            "PATH": "/usr/bin",
        }
        cleaned = ci.clean_env(ambient)
        self.assertEqual({"PATH": "/usr/bin"}, cleaned)

    def test_reapplies_explicit_overrides_last(self) -> None:
        """Overrides passed as keyword arguments take precedence over stripped ambient keys."""
        ambient = {"CI": "true", "PATH": "/usr/bin"}
        cleaned = ci.clean_env(ambient, CI="true")
        self.assertEqual({"PATH": "/usr/bin", "CI": "true"}, cleaned)

    def test_defaults_to_os_environ_when_none(self) -> None:
        """Read os.environ when no explicit mapping is given."""
        with patch.dict(
            os.environ, {"CI": "true", "GITHUB_BASE_SHA": "deadbeef"}, clear=False
        ):
            cleaned = ci.clean_env()
        self.assertNotIn("CI", cleaned)
        self.assertNotIn("GITHUB_BASE_SHA", cleaned)


class IsolatedEnvTests(unittest.TestCase):
    def test_patches_os_environ_to_the_cleaned_set(self) -> None:
        """os.environ is replaced with clean_env's result for the duration."""
        with (
            patch.dict(
                os.environ, {"CI": "true", "GITHUB_BASE_SHA": "deadbeef"}, clear=False
            ),
            ci.isolated_env(),
        ):
            self.assertNotIn("CI", os.environ)
            self.assertNotIn("GITHUB_BASE_SHA", os.environ)

    def test_overrides_are_visible_inside_the_context(self) -> None:
        """Overrides re-enable a stripped variable inside the context."""
        with (
            patch.dict(os.environ, {"CI": "true"}, clear=False),
            ci.isolated_env(CI="true"),
        ):
            self.assertEqual("true", os.environ.get("CI"))

    def test_restores_the_prior_environment_on_exit(self) -> None:
        """os.environ is restored once the context manager exits."""
        with patch.dict(os.environ, {"CI": "true"}, clear=False):
            with ci.isolated_env():
                pass
            self.assertEqual("true", os.environ.get("CI"))


class CiIsEnabledTests(unittest.TestCase):
    def test_explicit_environ_true_values(self) -> None:
        """Enable CI mode for case-insensitive, whitespace-padded 'true'."""
        for value in ("true", "True", " TRUE ", "tRuE"):
            with self.subTest(value=value):
                self.assertTrue(ci.ci_is_enabled({"CI": value}))

    def test_explicit_environ_false_or_missing(self) -> None:
        """Disable CI mode when CI is absent, empty, or not 'true'."""
        for environ in ({}, {"CI": ""}, {"CI": "false"}, {"CI": "1"}):
            with self.subTest(environ=environ):
                self.assertFalse(ci.ci_is_enabled(environ))

    def test_falls_back_to_os_environ_when_none(self) -> None:
        """Read os.environ when no explicit mapping is given."""
        with patch.dict(os.environ, {"CI": "true"}, clear=False):
            self.assertTrue(ci.ci_is_enabled())
        env_without_ci = dict(os.environ)
        env_without_ci.pop("CI", None)
        with patch.dict(os.environ, env_without_ci, clear=True):
            self.assertFalse(ci.ci_is_enabled())


if __name__ == "__main__":
    unittest.main()
