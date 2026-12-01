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
