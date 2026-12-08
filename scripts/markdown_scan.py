#!/usr/bin/env python3
"""Shared Markdown file-scanning helpers for repository check scripts.

``scripts/check_markdown_atx_headings.py`` and
``scripts/check_markdown_line_length.py`` each need to enumerate the
``*.md`` files in the repository's Markdown scans and to report paths
relative to the repository root. This module centralizes that logic so
the two checkers share one tested implementation instead of carrying two
independent copies.

Only the Python standard library (``pathlib``) is used, matching
``scripts/markdown_fence.py``.

Public surface:

``find_repo_markdown_files``
    Return the sorted ``*.md`` files under a root directory. Directory
    symlinks are not recursed into, which is sufficient to rule out
    symlink loops here: without recursed symlinked directories, each
    directory in the traversal is reached by exactly one path.
``relative_posix_path``
    Return a path as a posix path relative to a repository root when
    possible, and absolute posix otherwise.
"""

from __future__ import annotations

from pathlib import Path


def relative_posix_path(path_str: str, repo_root: Path) -> str:
    """Return *path_str* as a posix path relative to *repo_root* if possible.

    Resolves both absolute and relative inputs against the current working
    directory and derives the path relative to *repo_root*. If the path is
    outside *repo_root* (or fails to resolve), the posix representation of
    *path_str* is returned.
    """
    path = Path(path_str)
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except (ValueError, OSError, RuntimeError):
        return path.as_posix()


def find_repo_markdown_files(root: Path) -> list[Path]:
    """Return sorted ``*.md`` files under *root*.

    Traverses directories starting from *root*. Directory symlinks are not
    recursed into, matching the guard in
    ``scripts/check_gate_invariant.py``'s ``_case_insensitive_glob``
    (``if entry.is_dir() and not entry.is_symlink(): stack.append(entry)``,
    issue #792). Because a symlinked directory is never pushed onto the
    stack, a visited-directory-identity check is unnecessary here.
    """
    md_files: list[Path] = []
    stack: list[Path] = [root]
    while stack:
        current = stack.pop()
        try:
            for entry in current.iterdir():
                try:
                    if entry.is_dir() and not entry.is_symlink():
                        stack.append(entry)
                    elif entry.is_file() and entry.name.endswith(".md"):
                        md_files.append(entry)
                except OSError:
                    continue
        except OSError:
            continue
    return sorted(md_files)
