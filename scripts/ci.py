"""Shared CI-environment detection for repository check scripts."""

from __future__ import annotations

import os
from collections.abc import Mapping


def ci_is_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """Return whether *environ* (or ``os.environ``) sets ``CI`` to ``true``.

    This is the repository's ``CI=true`` convention, used by
    ``scripts/lint.py``'s and ``scripts/check_harness_integrity.py``'s
    ``--online-if-ci`` flags and ``scripts/check_spec_validator.py``'s
    fail-closed missing-base check, to gate behavior that should differ
    between CI and local runs. The comparison is case-insensitive and
    tolerates surrounding whitespace.

    *environ* defaults to ``os.environ`` so most callers can invoke this
    with no arguments. Callers that already hold a resolved environment
    mapping (such as ``check_spec_validator.resolve_base``), or that want
    isolation in tests, can pass one explicitly instead.
    """
    env = os.environ if environ is None else environ
    return env.get("CI", "").strip().casefold() == "true"
