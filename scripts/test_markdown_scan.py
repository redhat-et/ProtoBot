#!/usr/bin/env python3
"""Unit tests for scripts/markdown_scan.py."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import markdown_scan
else:
    import markdown_scan


class RelativePosixPathTests(unittest.TestCase):
    def test_resolves_relative_to_repo_root_from_subdirectory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp)
            subdir = tmp_repo / "subdir"
            subdir.mkdir()
            orig_cwd = Path.cwd()
            try:
                os.chdir(subdir)
                self.assertEqual(
                    "subdir/file.md",
                    markdown_scan.relative_posix_path("file.md", tmp_repo),
                )
            finally:
                os.chdir(orig_cwd)

    def test_falls_back_to_posix_path_outside_repo_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp) / "outside.md"
            original = markdown_scan.relative_posix_path(
                str(tmp_path), Path("/nonexistent-root")
            )
            self.assertEqual(tmp_path.as_posix(), original)


class FindRepoMarkdownFilesTests(unittest.TestCase):
    def test_handles_symlink_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp)
            nested = tmp_repo / "nested"
            nested.mkdir()
            (nested / "doc.md").write_text("# Heading\n", encoding="utf-8")
            try:
                (nested / "loop").symlink_to(nested)
            except (OSError, NotImplementedError):
                self.skipTest("Symlinks not supported on this platform")
            files = markdown_scan.find_repo_markdown_files(tmp_repo)
            self.assertEqual([nested / "doc.md"], files)

    def test_skips_symlinked_directories(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp1,
            tempfile.TemporaryDirectory() as tmp2,
        ):
            tmp_repo = Path(tmp1)
            outside = Path(tmp2)
            (outside / "external.md").write_text("# External\n", encoding="utf-8")
            nested = tmp_repo / "nested"
            nested.mkdir()
            (nested / "local.md").write_text("# Local\n", encoding="utf-8")
            try:
                (nested / "link_dir").symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("Symlinks not supported on this platform")
            files = markdown_scan.find_repo_markdown_files(tmp_repo)
            self.assertEqual([nested / "local.md"], files)

    def test_returns_sorted_markdown_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_repo = Path(tmp)
            (tmp_repo / "b.md").write_text("# B\n", encoding="utf-8")
            (tmp_repo / "a.md").write_text("# A\n", encoding="utf-8")
            (tmp_repo / "ignored.txt").write_text("nope\n", encoding="utf-8")
            files = markdown_scan.find_repo_markdown_files(tmp_repo)
            self.assertEqual([tmp_repo / "a.md", tmp_repo / "b.md"], files)


if __name__ == "__main__":
    unittest.main()
