#!/usr/bin/env python3
"""Unit tests for scripts/host_tool.py."""

from __future__ import annotations

import unittest
from unittest.mock import patch

if __package__:
    from scripts import host_tool
else:
    import host_tool


class ResolveHostBinaryTests(unittest.TestCase):
    def test_resolve_from_path(self) -> None:
        with (
            patch("shutil.which", return_value="/custom/bin/bash"),
            patch("os.path.isfile", return_value=True),
        ):
            self.assertEqual("/custom/bin/bash", host_tool.resolve_host_binary("bash"))

    def test_resolve_from_fallback_candidates(self) -> None:
        with (
            patch("shutil.which", return_value=None),
            patch("os.path.isfile", side_effect=lambda p: p == "/bin/bash"),
        ):
            self.assertEqual("/bin/bash", host_tool.resolve_host_binary("bash"))

    def test_resolve_prefers_usr_bin_when_bin_is_absent(self) -> None:
        with (
            patch("shutil.which", return_value=None),
            patch("os.path.isfile", side_effect=lambda p: p == "/usr/bin/bash"),
        ):
            self.assertEqual("/usr/bin/bash", host_tool.resolve_host_binary("bash"))

    def test_resolve_returns_none_when_nothing_is_found(self) -> None:
        with (
            patch("shutil.which", return_value=None),
            patch("os.path.isfile", return_value=False),
        ):
            self.assertIsNone(host_tool.resolve_host_binary("nonexistent_binary"))

    def test_resolve_accepts_explicit_candidates(self) -> None:
        with (
            patch("shutil.which", return_value=None),
            patch("os.path.isfile", side_effect=lambda p: p == "/opt/tool/bin/tool"),
        ):
            self.assertEqual(
                "/opt/tool/bin/tool",
                host_tool.resolve_host_binary(
                    "tool", candidates=("/opt/tool/bin/tool",)
                ),
            )

    def test_which_result_that_is_not_a_file_is_skipped(self) -> None:
        # shutil.which can report a stale or non-regular-file path;
        # resolution must fall through to the next candidate instead
        # of returning something that is not actually a file.
        with (
            patch("shutil.which", return_value="/stale/bash"),
            patch("os.path.isfile", side_effect=lambda p: p == "/bin/bash"),
        ):
            self.assertEqual("/bin/bash", host_tool.resolve_host_binary("bash"))


class RequireHostBinaryTests(unittest.TestCase):
    def test_require_host_binary_returns_the_resolved_path(self) -> None:
        with (
            patch("shutil.which", return_value="/custom/bin/bash"),
            patch("os.path.isfile", return_value=True),
        ):
            self.assertEqual("/custom/bin/bash", host_tool.require_host_binary("bash"))

    def test_require_host_binary_raises_when_missing(self) -> None:
        with (
            patch("shutil.which", return_value=None),
            patch("os.path.isfile", return_value=False),
            self.assertRaises(RuntimeError),
        ):
            host_tool.require_host_binary("nonexistent_binary")

    def test_require_host_binary_error_names_the_binary(self) -> None:
        with (
            patch("shutil.which", return_value=None),
            patch("os.path.isfile", return_value=False),
            self.assertRaises(RuntimeError) as ctx,
        ):
            host_tool.require_host_binary("nonexistent_binary")
        message = str(ctx.exception)
        self.assertIn("nonexistent_binary", message)
        self.assertIn(
            "searched PATH and: /bin/nonexistent_binary, /usr/bin/nonexistent_binary",
            message,
        )

    def test_require_host_binary_with_empty_candidates_reports_path_only(
        self,
    ) -> None:
        with (
            patch("shutil.which", return_value=None),
            patch("os.path.isfile", return_value=False),
            self.assertRaises(RuntimeError) as ctx,
        ):
            host_tool.require_host_binary("x", candidates=())
        message = str(ctx.exception)
        self.assertIn("searched PATH only", message)
        self.assertNotIn("/bin/x", message)
        self.assertNotIn("/usr/bin/x", message)
        self.assertNotIn("standard system locations", message)

    def test_require_host_binary_with_custom_candidates_does_not_claim_standard_locations(
        self,
    ) -> None:
        with (
            patch("shutil.which", return_value=None),
            patch("os.path.isfile", return_value=False),
            self.assertRaises(RuntimeError) as ctx,
        ):
            host_tool.require_host_binary("x", candidates=("/opt/x",))
        message = str(ctx.exception)
        self.assertIn("searched PATH and: /opt/x", message)
        self.assertNotIn("standard system locations", message)


if __name__ == "__main__":
    unittest.main()
