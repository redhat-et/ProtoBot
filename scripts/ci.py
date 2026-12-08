"""Shared CI-environment detection for repository check scripts."""

from __future__ import annotations

import os
import unittest.mock
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

# Prefixes stripped from the ambient environment by ``clean_env``.
# ``GITHUB_`` and the CI event-base variables (``PUSH_BEFORE_SHA`` and
# friends, stripped individually below) carry comparison-base inputs;
# ``PRE_COMMIT_`` carries both ``PRE_COMMIT_FROM_REF`` (another
# comparison-base input) and cache/config state such as
# ``PRE_COMMIT_HOME``; ``BASELINE_`` and ``PROTOBOT_`` carry check-specific
# overrides (e.g. ``PROTOBOT_VALIDATOR_BASE``).
_STRIPPED_PREFIXES: tuple[str, ...] = (
    "GITHUB_",
    "PRE_COMMIT_",
    "BASELINE_",
    "PROTOBOT_",
)

# Individual keys stripped from the ambient environment by ``clean_env``,
# in addition to the stripped prefixes above.
_STRIPPED_KEYS: frozenset[str] = frozenset({"CI", "ZIZMOR_NO_ONLINE_AUDITS"})


def _stripped_event_base_vars() -> frozenset[str]:
    """Return every CI event-base variable name ``clean_env`` strips.

    ``git_base`` is imported here, not at module import time, like
    ``lint._ci_is_enabled``'s ``ci`` import: deferring it means a bare import
    of ``git_base`` does not have to resolve from this module's own directory
    when it is reached as ``scripts.ci`` rather than run directly -- it
    resolves instead via the entry script's base directory fallback (ADR-0005).
    The gate-invariant checker's scanner inspects a reached dependency's
    imports at every nesting depth, so deferring the import does not hide it
    from the scanner.

    Includes every value in ``git_base.EVENT_BASE_ENV_VARS``
    (``PULL_REQUEST_BASE_SHA``, ``MERGE_GROUP_BASE_SHA``,
    ``PUSH_BEFORE_SHA``) plus ``WORKFLOW_DISPATCH_BASE_SHA``, which
    ``scripts/select_comparison_base.py`` consumes for the
    ``workflow_dispatch`` event but which is not part of
    ``EVENT_BASE_ENV_VARS`` (that map only covers events
    ``git_base.resolve_comparison_base`` forwards).
    """
    try:
        import git_base
    except ImportError:  # imported as ``scripts.<module>``
        from scripts import git_base
    return frozenset(
        {*git_base.EVENT_BASE_ENV_VARS.values(), "WORKFLOW_DISPATCH_BASE_SHA"}
    )


def clean_env(
    environ: Mapping[str, str] | None = None, **overrides: str
) -> dict[str, str]:
    """Return *environ* (or ``os.environ``) without ambient CI variables.

    Strips every key starting with one of ``_STRIPPED_PREFIXES``
    (``GITHUB_``, ``PRE_COMMIT_``, ``BASELINE_``, ``PROTOBOT_``), every key
    in ``_STRIPPED_KEYS`` (``CI``, ``ZIZMOR_NO_ONLINE_AUDITS``), and every
    CI event-base variable (``PULL_REQUEST_BASE_SHA``,
    ``MERGE_GROUP_BASE_SHA``, ``PUSH_BEFORE_SHA``,
    ``WORKFLOW_DISPATCH_BASE_SHA``). Every other ambient variable (e.g.
    ``PATH``, ``HOME``) is kept so subprocesses such as ``git`` keep
    working.

    *overrides* is applied last, after stripping, so a caller can
    selectively re-enable a variable the strip removed (e.g.
    ``clean_env(CI="true")``).

    This centralizes the environment isolation that
    ``scripts/test_check_baseline_ratchet.py``,
    ``scripts/test_check_adr_amendments.py``, ``scripts/test_lint.py``,
    and ``scripts/test_check_spec_validator.py`` previously each
    re-implemented, partially and divergently.
    """
    source = os.environ if environ is None else environ
    stripped_keys = _STRIPPED_KEYS | _stripped_event_base_vars()
    cleaned = {
        key: value
        for key, value in source.items()
        if not key.startswith(_STRIPPED_PREFIXES) and key not in stripped_keys
    }
    cleaned.update(overrides)
    return cleaned


@contextmanager
def isolated_env(**overrides: str) -> Iterator[None]:
    """Patch ``os.environ`` to ``clean_env(**overrides)`` for the duration.

    Wraps ``unittest.mock.patch.dict(os.environ, clean_env(**overrides),
    clear=True)``. Intended for tests that exercise a check script's
    default (ambient-environment) comparison-base resolution without
    CI or event-base variables leaking in from the test process itself.
    """
    with unittest.mock.patch.dict(os.environ, clean_env(**overrides), clear=True):
        yield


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
