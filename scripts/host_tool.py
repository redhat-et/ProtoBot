#!/usr/bin/env python3
"""Shared host-binary resolution for repository gate test scripts.

``scripts/test_lint.py`` and ``scripts/test_select_comparison_base.py``
each shell out to ``bash`` to exercise a workflow step's ``run:``
script. The gate rehearsal runs hooks under a minimal ``PATH`` that may
hold no ``bash``, even though the host has one at a fixed location
(``/bin/bash`` or ``/usr/bin/bash``), so both files grew the same
candidate-resolution block independently. This module centralizes that
primitive so new and existing gate tests share one tested
implementation instead of re-deriving it (following the
``scripts/git_base.py`` precedent for Git comparison-base resolution).

Only the Python standard library (``os``, ``shutil``) is used, so this
module stays importable from a ``language: system`` pre-commit hook
with no ``additional_dependencies``.

Public surface:

``resolve_host_binary``
    Resolve a host binary's absolute path, trying ``shutil.which``
    first and then common system locations. Returns ``None`` when the
    binary cannot be found anywhere searched, for a caller to which
    the binary is optional.
``require_host_binary``
    Resolve a host binary the caller cannot proceed without. Raises
    ``RuntimeError`` with a descriptive message instead of returning
    ``None``, so a gate test that requires the binary fails loudly
    rather than calling ``unittest.TestCase.skipTest`` -- a skipped
    test only fails CI because of the ``fail_on_skip`` check in
    ``.github/workflows/ci-workflow.yaml``, which should not be the
    only guard against a gate test silently not running.
"""

from __future__ import annotations

import os
import shutil


def _default_candidates(name: str) -> tuple[str, ...]:
    """Return the standard system fallback locations for *name*."""
    return (f"/bin/{name}", f"/usr/bin/{name}")


def resolve_host_binary(
    name: str, candidates: tuple[str, ...] | None = None
) -> str | None:
    """Return the absolute path to the host binary *name*, or ``None``.

    Tries ``shutil.which(name)`` first (so a ``PATH`` override wins),
    then *candidates* in order. *candidates* defaults to the common
    system locations ``/bin/<name>`` and ``/usr/bin/<name>``, so a
    minimal ``PATH`` that omits *name* still finds a host install at a
    fixed location.

    Each candidate is confirmed with ``os.path.isfile`` before it is
    returned, so a stale or non-existent path is skipped in favor of
    the next candidate.
    """
    search_candidates = _default_candidates(name) if candidates is None else candidates
    search = (shutil.which(name), *search_candidates)
    return next((path for path in search if path and os.path.isfile(path)), None)


def require_host_binary(name: str, candidates: tuple[str, ...] | None = None) -> str:
    """Return the absolute path to the host binary *name*.

    Delegates resolution to ``resolve_host_binary``. Raises
    ``RuntimeError`` when *name* cannot be found, naming the searched
    locations, instead of returning ``None`` -- callers for which
    *name* is required (not optional) must fail the test rather than
    skip it.
    """
    resolved = resolve_host_binary(name, candidates)
    if resolved is None:
        search_candidates = (
            _default_candidates(name) if candidates is None else candidates
        )
        if search_candidates:
            searched = f"searched PATH and: {', '.join(search_candidates)}"
        else:
            searched = "searched PATH only"
        raise RuntimeError(
            f"{name!r} is required but was not found ({searched}); "
            f"PATH={os.environ.get('PATH', '')!r}"
        )
    return resolved
