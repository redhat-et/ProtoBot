#!/usr/bin/env python3
"""Shared Git comparison-base resolution for repository check scripts.

``scripts/check_adr_amendments.py``, ``scripts/check_spec_validator.py``,
and ``scripts/check_baseline_ratchet.py`` each grew their own ad-hoc
logic for picking the git revision a working tree is compared against.
Independently, each one missed something: a CI environment variable, a
shallow-clone edge case, or rejection of an option-like ref (``-h``,
``--upload-pack=...``) that git would otherwise interpret as a flag
instead of a revision. This module centralizes the primitives so new
and existing checks share one tested implementation instead of
re-deriving it.

Only Python standard library modules are used (``os``, ``re``,
``subprocess``, ``pathlib``), matching ``scripts/go_dependency_errors.py``.

Public surface:

``is_safe_git_ref``
    Reject a candidate ref/SHA that could be parsed as a git option
    (leading ``-``) or smuggle a path (``:``) instead of naming a
    revision.
``is_safe_revision_expression``
    Return True when a revision expression is non-empty, does not start
    with ``-``, and contains no ``:``.
``resolve_revision_commit``
    Resolve an explicit revision expression to a commit SHA in a
    repository, validating with ``is_safe_revision_expression`` and
    running ``git rev-parse --verify --quiet --end-of-options
    <ref>^{commit}``.
``git_ref_exists`` / ``git_commit_sha``
    Check whether a ref resolves to a commit, or resolve it to a SHA.
``git_merge_base``
    Compute the merge base of ``<ref>`` and ``<head_ref>`` with
    ``git merge-base --end-of-options``.
``is_ancestor``
    Return True only when git confirms ``<ancestor>`` is an ancestor of
    ``<descendant>``. Returns False on any validation or git failure, so
    callers fail closed instead of trusting an unverified ancestry.
``EVENT_BASE_ENV_VARS``
    Map each event that ``resolve_comparison_base`` forwards to the
    environment variable a workflow step populates with that event's
    base SHA.
``ci_base_input_state``
    Report the state of one CI base input in one sentence: not set,
    set but resolving to no commit, or set but producing no comparison
    base.
``build_ci_missing_base_message``
    Build the diagnostic a check prints when CI resolves no comparison
    base. ``prefix`` is prepended; it names no fetch and suggests no
    remedy.
``resolve_comparison_base``
    Resolve the comparison base for a check, trying in order: an
    explicit override, ``PRE_COMMIT_FROM_REF``, ``GITHUB_BASE_SHA``,
    ``GITHUB_BASE_REF``, CI event base fields (``PULL_REQUEST_BASE_SHA``
    for a ``pull_request`` event, ``MERGE_GROUP_BASE_SHA`` for a
    ``merge_group`` event, ``PUSH_BEFORE_SHA`` for a ``push`` event),
    and finally default-branch candidates. CI callers pass
    ``default_candidates=()`` and forward only the event base fields,
    so no CI run probes default-branch refs; the default candidates
    apply to local runs only. Returns
    ``(merge_base, is_head)`` where ``is_head`` is True only when the
    resolved base equals ``HEAD`` (a legitimate self-comparison, not a
    failure). Returns ``(None, False)`` when nothing resolves
    (deterministic fail-closed): callers decide how to treat a missing
    base rather than silently comparing a tree with itself. Shallow-
    clone remediation (such as deepening history when a merge-base
    cannot be computed) is left to each caller; this function performs
    purely local git queries and does not attempt network operations.

An explicit override is trusted directly once it is confirmed to exist:
it is returned as given, not reduced to a merge base, so a caller that
deliberately named a revision gets exactly that revision back. Every
other candidate is reduced to its merge base with ``HEAD``, so a
diverged feature branch is compared against where it branched rather
than the base branch's current tip.

``SelfComparisonError``
    Raised by ``reject_self_comparison`` when a comparison base equals
    ``HEAD`` in CI.
``self_comparison_message``
    Build the standard diagnostic naming *label* (e.g. ``"the
    comparison base"`` or a CI input's env var name) as equal to
    ``HEAD``, shared so every check script that rejects a
    self-comparison in CI reports the same wording.
``is_self_comparison``
    Return whether a candidate ref or SHA resolves to the same commit
    as ``HEAD``.
``reject_self_comparison``
    Raise ``SelfComparisonError`` when *base* equals ``HEAD`` under CI.
    Accepts the ``is_head`` a caller already computed (typically from
    ``resolve_comparison_base``'s return tuple) so this function runs
    no additional ``git`` subprocess in the common case; it falls back
    to ``is_self_comparison`` only when *is_head* is not supplied. This
    centralizes the self-comparison guard that
    ``scripts/check_baseline_ratchet.py``,
    ``scripts/check_spec_validator.py``,
    ``scripts/select_comparison_base.py``, and ``ci/run.py`` each used
    to implement separately.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

DEFAULT_BASE_REF_CANDIDATES: tuple[str, ...] = (
    "upstream/main",
    "origin/main",
    "main",
)

# GitHub Actions event name -> the environment variable a workflow step
# populates with that event's base SHA (``pull_request.base.sha``,
# ``merge_group.base_sha``, ``push.before``). Wiring a workflow to set
# these is left to the caller; this module only consumes them.
EVENT_BASE_ENV_VARS: dict[str, str] = {
    "pull_request": "PULL_REQUEST_BASE_SHA",
    "merge_group": "MERGE_GROUP_BASE_SHA",
    "push": "PUSH_BEFORE_SHA",
}

# A ref/SHA safe to pass as a bare git revision argument: non-empty, no
# leading ``-`` (option injection, e.g. ``-h`` or ``--upload-pack=...``
# being parsed as a flag instead of a revision), and no ``:`` (path
# smuggling via ``ref:path`` where an attacker-controlled "ref" reads an
# unintended file).
_SAFE_REF = re.compile(r"^(?!-)[A-Za-z0-9._/@+~-]+$")


def is_safe_git_ref(ref: str) -> bool:
    """Return True when *ref* is safe to pass as a bare git revision argument."""
    return bool(ref) and _SAFE_REF.fullmatch(ref) is not None


def is_safe_revision_expression(ref: str) -> bool:
    """Return True when *ref* is non-empty, does not start with '-', and contains no ':'."""
    return bool(ref) and not ref.startswith("-") and ":" not in ref


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str] | None:
    """Run ``git`` in *repo_root*, or return None if git cannot be run at all."""
    try:
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            cwd=str(repo_root),
            check=False,
        )
    except FileNotFoundError:
        return None


def git_commit_sha(repo_root: Path, ref: str) -> str | None:
    """Return the commit SHA *ref* resolves to in *repo_root*, or None.

    Runs ``git rev-parse --verify --quiet --end-of-options <ref>^{commit}``.
    """
    if not is_safe_git_ref(ref):
        return None
    result = _run_git(
        repo_root,
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{ref}^{{commit}}",
    )
    if result is None or result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha or None


def resolve_revision_commit(repo_root: Path, ref: str) -> str | None:
    """Resolve a revision expression to a commit SHA in *repo_root*, or None.

    Validates *ref* with ``is_safe_revision_expression``, then runs
    ``git rev-parse --verify --quiet --end-of-options <ref>^{commit}``.
    """
    if not is_safe_revision_expression(ref):
        return None
    result = _run_git(
        repo_root,
        "rev-parse",
        "--verify",
        "--quiet",
        "--end-of-options",
        f"{ref}^{{commit}}",
    )
    if result is None or result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha or None


def git_ref_exists(repo_root: Path, ref: str) -> bool:
    """Return True when *ref* names a commit in *repo_root*."""
    return git_commit_sha(repo_root, ref) is not None


def git_merge_base(repo_root: Path, ref: str, head_ref: str = "HEAD") -> str | None:
    """Return the merge-base commit of *ref* and *head_ref*, or None.

    Runs ``git merge-base --end-of-options <ref> <head_ref>``. For two
    commits git merge-base is symmetric; passing *ref* followed by
    *head_ref* matches the parameter order.
    """
    if not is_safe_git_ref(ref) or not is_safe_git_ref(head_ref):
        return None
    result = _run_git(repo_root, "merge-base", "--end-of-options", ref, head_ref)
    if result is None or result.returncode != 0:
        return None
    sha = result.stdout.strip()
    return sha or None


def is_ancestor(repo_root: Path, ancestor: str, descendant: str) -> bool:
    """Return True when *ancestor* is an ancestor of *descendant*.

    Runs ``git merge-base --is-ancestor --end-of-options``. Returns False
    on any validation or git failure, so callers fail closed instead of
    trusting an unverified ancestry.
    """
    if not is_safe_git_ref(ancestor) or not is_safe_git_ref(descendant):
        return False
    result = _run_git(
        repo_root,
        "merge-base",
        "--is-ancestor",
        "--end-of-options",
        ancestor,
        descendant,
    )
    return result is not None and result.returncode == 0


def ci_base_input_state(repo_root: Path, environ: dict[str, str], name: str) -> str:
    """Return one sentence describing the state of the CI input *name*."""
    value = environ.get(name, "").strip()
    if not value:
        return f"{name} is not set."
    if not git_ref_exists(repo_root, value):
        return f"{name} is set but resolves to no commit in this checkout."
    return f"{name} is set but produced no comparison base."


def build_ci_missing_base_message(
    repo_root: Path, environ: dict[str, str], prefix: str = ""
) -> str:
    """Return the diagnostic callers print when CI resolves no base.

    The diagnostic names the ``GITHUB_EVENT_NAME`` value and the state
    of each CI base input the event selects: ``GITHUB_BASE_SHA``,
    which applies to every event, plus the event's base variable. Each
    selected input is not set, resolves to no commit in the checkout,
    or produces no comparison base. A set input for another event is
    reported as ignored, never as unresolved. The message also states
    that CI ignores ``GITHUB_BASE_REF`` and default-branch refs, and
    that the run refuses to compare the working tree with ``HEAD``.
    It validates no input syntax and suggests no fetch. *prefix* is
    prepended to the message. It defaults to ``""``.
    """
    event = environ.get("GITHUB_EVENT_NAME", "").strip()
    if event:
        event_text = f"GITHUB_EVENT_NAME: {event}"
    else:
        event_text = "GITHUB_EVENT_NAME is not set"
    event_var = EVENT_BASE_ENV_VARS.get(event)
    states = [ci_base_input_state(repo_root, environ, "GITHUB_BASE_SHA")]
    if event_var:
        states.append(ci_base_input_state(repo_root, environ, event_var))
    for var in EVENT_BASE_ENV_VARS.values():
        if var != event_var and environ.get(var, "").strip():
            ignored_for = f"a {event} event" if event else "this event"
            states.append(f"{var} is set but ignored for {ignored_for}.")
    return (
        f"{prefix}no comparison base resolved in CI. {event_text}. "
        f"{' '.join(states)} "
        "GITHUB_BASE_REF and default-branch refs are ignored in CI. "
        "Refusing to compare the working tree with HEAD."
    )


def _event_base_candidate(environ: dict[str, str]) -> str | None:
    """Return the CI event base SHA selected by ``GITHUB_EVENT_NAME``, or None."""
    event = environ.get("GITHUB_EVENT_NAME", "").strip()
    env_var = EVENT_BASE_ENV_VARS.get(event)
    if env_var is None:
        return None
    value = environ.get(env_var, "").strip()
    return value or None


def resolve_comparison_base(
    repo_root: Path,
    explicit_ref: str | None = None,
    env: dict[str, str] | None = None,
    default_candidates: tuple[str, ...] = DEFAULT_BASE_REF_CANDIDATES,
) -> tuple[str | None, bool]:
    """Resolve the comparison base ref and whether it equals HEAD.

    Priority order:

    1. *explicit_ref*, when provided. Returned as given once confirmed to
       exist (not reduced to a merge base); unresolvable or unsafe means
       fail closed (``(None, False)``) rather than falling through, since
       a caller-named override that cannot be honored should not be
       silently replaced by an automatically discovered base.
    2. ``PRE_COMMIT_FROM_REF``.
    3. ``GITHUB_BASE_SHA``.
    4. ``GITHUB_BASE_REF`` (probing ``origin/<ref>`` then ``<ref>``).
    5. The CI event base field selected by ``GITHUB_EVENT_NAME``
       (``PULL_REQUEST_BASE_SHA``, ``MERGE_GROUP_BASE_SHA``, or
       ``PUSH_BEFORE_SHA``).
    6. *default_candidates* (``upstream/main``, ``origin/main``, ``main``
       by default). CI callers pass ``()`` so no default-branch ref is
       probed in CI.

    Every candidate from tiers 2-6 is skipped when unsafe (see
    ``is_safe_git_ref``) or when it does not resolve to a commit, and is
    then reduced to its merge base with HEAD. Returns
    ``(merge_base, is_head)``; ``is_head`` is True only when the
    resolved base equals HEAD. Returns ``(None, False)`` when nothing
    resolves (deterministic fail-closed).

    Shallow-clone remediation (e.g. deepening the clone when a candidate
    ref exists but its merge-base with HEAD cannot be computed due to
    shallow history) is each caller's own responsibility; this function
    performs purely local git queries and never attempts network
    operations or history deepening.
    """
    environ = os.environ if env is None else env

    if explicit_ref is not None:
        ref = explicit_ref.strip()
        if not ref or not is_safe_git_ref(ref) or not git_ref_exists(repo_root, ref):
            return None, False
        head = git_commit_sha(repo_root, "HEAD")
        sha = git_commit_sha(repo_root, ref)
        return ref, sha is not None and sha == head

    head = git_commit_sha(repo_root, "HEAD")

    candidates: list[str] = []
    from_ref = environ.get("PRE_COMMIT_FROM_REF", "").strip()
    if from_ref:
        candidates.append(from_ref)
    base_sha = environ.get("GITHUB_BASE_SHA", "").strip()
    if base_sha:
        candidates.append(base_sha)
    base_ref = environ.get("GITHUB_BASE_REF", "").strip()
    if base_ref:
        candidates.append(f"origin/{base_ref}")
        candidates.append(base_ref)
    event_ref = _event_base_candidate(environ)
    if event_ref:
        candidates.append(event_ref)
    candidates.extend(default_candidates)

    for candidate in candidates:
        if not is_safe_git_ref(candidate):
            continue
        if not git_ref_exists(repo_root, candidate):
            continue
        merge_base = git_merge_base(repo_root, candidate)
        if merge_base:
            return merge_base, merge_base == head
    return None, False


class SelfComparisonError(Exception):
    """The resolved comparison base equals HEAD; CI must not proceed."""


def self_comparison_message(label: str = "comparison base") -> str:
    """Return the standard diagnostic naming *label* as equal to HEAD.

    *label* names the base being rejected (e.g. ``"the comparison
    base"``, ``"comparison base <sha>"``, or a CI input's env var name
    such as ``PULL_REQUEST_BASE_SHA``) and is used, unmodified, as the
    sentence's subject, so every check script that rejects a
    self-comparison in CI reports identical wording apart from the
    label.
    """
    return (
        f"{label} equals HEAD; refusing to compare the working tree with itself in CI"
    )


def is_self_comparison(repo_root: Path, base: str) -> bool:
    """Return whether *base* resolves to the same commit as HEAD."""
    head_sha = git_commit_sha(repo_root, "HEAD")
    base_sha = git_commit_sha(repo_root, base)
    return base_sha is not None and head_sha is not None and base_sha == head_sha


def reject_self_comparison(
    repo_root: Path,
    base: str,
    is_head: bool | None = None,
    is_ci: bool | None = None,
    label: str = "comparison base",
) -> None:
    """Raise ``SelfComparisonError`` when *base* equals HEAD under CI.

    *is_head*, when the caller already has it (typically from
    ``resolve_comparison_base``'s return tuple), is used directly so
    this function runs no additional ``git`` subprocess, avoiding the
    redundant ``git_commit_sha`` calls each consumer used to run after
    already computing the same equality. When *is_head* is ``None`` it
    is computed here using :func:`is_self_comparison`.

    *is_ci* defaults to ``None``, which this function treats the same
    as ``False`` (no rejection): a self-comparison is a legitimate
    outcome outside CI (e.g. no base resolved locally), so callers that
    run in both local and CI contexts must pass their own CI detection
    explicitly (e.g. ``scripts.ci.ci_is_enabled``); this module has no
    CI-detection primitive of its own.

    *label* names the base being rejected in the diagnostic; see
    :func:`self_comparison_message`.
    """
    if not is_ci:
        return
    if is_head is None:
        is_head = is_self_comparison(repo_root, base)
    if is_head:
        raise SelfComparisonError(self_comparison_message(label))
