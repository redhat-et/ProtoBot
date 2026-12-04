#!/usr/bin/env python3
"""Reject ``.skillsaw-baseline.json`` ceiling increases against a base branch.

A ``baseline_mode: "ceiling"`` entry is a one-way ratchet: its ``value`` may
stay the same or decrease, but it must not increase relative to the base
branch. skillsaw itself only compares the working tree against the committed
baseline, so bumping the ceiling in the same change would otherwise pass.

A ceiling entry may not be dropped from ``.skillsaw-baseline.json`` while its
file still exists in the repository. If a tracked file shrinks below its
``.skillsaw.yaml`` warn threshold, skillsaw stops emitting a finding for it,
and regenerating the baseline then omits the ceiling entirely. Dropping a
ceiling is accepted only when the file itself was removed from the repository.

For the tracked ``AGENTS.md`` context-budget ceiling, the configured
``rules.context-budget.limits.agents-md`` warn limit in ``.skillsaw.yaml`` must
stay at or below the recorded baseline ceiling. Otherwise skillsaw can stop
emitting the finding before the file grows past the ceiling, creating the same
silent-ceiling-loss path.

Non-ceiling baseline entries are frozen on existing files: a non-ceiling
violation newly suppressed in ``.skillsaw-baseline.json`` for a ``file_path``
that already existed on the base branch is rejected, so agents cannot
grandfather a style, lint, or section-length violation they introduced by
appending a baseline entry instead of fixing it. A non-ceiling entry is
accepted only when it is already present on the base branch (grandfathered)
or its ``file_path`` did not exist there (a newly introduced file).
Base file existence is checked case-insensitively with Unicode
normalization so casing variations cannot bypass the ratchet on existing
files.

When no base resolves and ``CI=true``, the check fails closed before any
suppression comparison runs. ``compare_baseline_suppressions`` also fails
closed in CI when a caller passes no base git ref, which guards direct
callers. In local non-CI runs, suppression checks are skipped with a
non-blocking warning to avoid blocking offline commits and developer
workflows when base history is absent. To enforce suppression
verification locally, pass an explicit ``--base-ref`` pointing to a
valid local git ref.

Runs as the ``baseline-ratchet`` CI hook (``.github/pre-commit-ci.yaml``);
it is not a local pre-commit hook. The comparison base derives from the
GitHub event when ``CI=true`` (see ``scripts/ci.py``). ``GITHUB_EVENT_NAME`` selects
the event base input: ``PULL_REQUEST_BASE_SHA`` for a ``pull_request``
event, ``MERGE_GROUP_BASE_SHA`` for a ``merge_group`` event, and
``PUSH_BEFORE_SHA`` for a ``push`` event. ``GITHUB_BASE_SHA`` applies to
every event and carries the value the workflow derived from the event
(``scripts/select_comparison_base.py`` supplies it). Under ``CI=true``
the check ignores ``GITHUB_BASE_REF`` and the default-branch refs, and
passes no default candidates, so a CI run compares against the event
base only. Outside CI the candidates come from the ambient environment
and include ``PRE_COMMIT_FROM_REF``, ``GITHUB_BASE_SHA``,
``GITHUB_BASE_REF`` (as ``origin/<name>`` then ``<name>``), the event
base selected by ``GITHUB_EVENT_NAME``, and the default-branch
candidates (``upstream/main``, ``origin/main``, ``main``), so a local
run needs no event payload. An explicit ``--base-ref`` always wins and
is validated. Every automatic candidate is reduced to its merge base
with ``HEAD``. When no base resolves and ``CI=true``, the check exits 1
and names the event and the missing or unresolvable input. A base that
resolves to ``HEAD`` in ``CI=true`` also fails closed instead of comparing
the working tree with itself. Outside CI the check exits 0 with a warning
so the rest of ``pre-commit run -a`` can finish.

Ref safety (rejecting option-like and path-smuggling candidates) and the
core git primitives (``git_commit_sha``, ``git_merge_base``) are aliased
from the shared ``scripts/git_base.py`` helper, aligning with
``scripts/check_adr_amendments.py`` and
``scripts/check_spec_validator.py``. A local ``git_ref_exists`` wrapper
is kept for patch compatibility.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

try:
    import git_base
except ImportError:  # imported as ``scripts.<module>``
    from scripts import git_base

try:
    from ci import ci_is_enabled as _ci_is_enabled
except ImportError:  # imported as ``scripts.<module>``
    from scripts.ci import ci_is_enabled as _ci_is_enabled

REPO_ROOT = Path(__file__).resolve().parent.parent
BASELINE_RELATIVE_PATH = ".skillsaw-baseline.json"
SKILLSAW_CONFIG_RELATIVE_PATH = ".skillsaw.yaml"
AGENTS_MD_RELATIVE_PATH = "AGENTS.md"
AGENTS_MD_LIMIT_KEY = "agents-md"
CONTEXT_BUDGET_RULE_ID = "context-budget"
_CONTROL_BYTES = re.compile(r"[\x00-\x1f\x7f]")
# Event name -> the event base variable the CI path consults for it.
# The authoritative event-to-variable mapping lives in
# ``git_base.EVENT_BASE_ENV_VARS``.
CI_EVENT_BASE_ENV_VARS = git_base.EVENT_BASE_ENV_VARS
# Variables forwarded to ``git_base.resolve_comparison_base`` under CI.
# Under CI the script withholds ``GITHUB_BASE_REF`` and the default
# candidates because the shared helper would probe mutable branch tips.
# ``GITHUB_BASE_SHA`` applies to every event and carries the value the
# workflow derived from the event (``scripts/select_comparison_base.py``).
CI_FORWARDED_ENV_VARS = (
    "GITHUB_EVENT_NAME",
    "GITHUB_BASE_SHA",
    *CI_EVENT_BASE_ENV_VARS.values(),
)


def sanitize_log_string(value: str) -> str:
    """Strip CR/LF, ASCII control bytes, and ASCII '::' from log strings."""
    sanitized = _CONTROL_BYTES.sub("", value)
    while "::" in sanitized:
        sanitized = sanitized.replace("::", "")
    return sanitized


class BaselineRatchetError(ValueError):
    """The working-tree or base baseline cannot be compared."""


# Shared with scripts/check_adr_amendments.py and
# scripts/check_spec_validator.py via scripts/git_base.py, so the three
# checks reject option-injecting and path-smuggling refs the same way.
is_safe_ref = git_base.is_safe_git_ref
git_commit_sha = git_base.git_commit_sha
git_merge_base = git_base.git_merge_base


def git_ref_exists(repo_root: Path, ref: str) -> bool:
    """Return True when *ref* names a commit in *repo_root*.

    Calls the module-level ``git_commit_sha`` (not ``git_base`` directly)
    so a test that patches ``git_commit_sha`` on this module also changes
    what this function sees.
    """
    return git_commit_sha(repo_root, ref) is not None


def _git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run a git command in *repo_root* and return the completed process."""
    return subprocess.run(
        ["git", *args],
        capture_output=True,
        text=True,
        cwd=str(repo_root),
        check=False,
    )


def git_show_file(repo_root: Path, ref: str, path: str) -> str | None:
    """Return the contents of *path* at *ref*, or ``None`` if it is missing.

    *ref* must already have been validated with :func:`git_ref_exists`.
    """
    result = _git(repo_root, "show", f"{ref}:{path}")
    if result.returncode != 0:
        return None
    return result.stdout


def is_ci_environment() -> bool:
    """Return True when running in a CI environment (``CI=true``)."""
    return _ci_is_enabled()


def build_ci_missing_base_message(repo_root: Path, environ: dict[str, str]) -> str:
    """Return the diagnostic ``check_repo`` prints when CI resolves no base.

    Wrapper over ``git_base.build_ci_missing_base_message`` with the
    ratchet error prefix, so ``check_repo`` has one diagnostic builder.
    """
    return git_base.build_ci_missing_base_message(
        repo_root, environ, "ERROR: baseline ratchet failed: "
    )


def _resolve_base_ref_and_is_head(
    repo_root: Path,
    environ: dict[str, str] | None = None,
) -> tuple[str | None, bool]:
    """Return ``(base, is_head)`` for the auto-detected comparison base.

    Mirrors :func:`resolve_base_ref`'s auto-detection branch (no
    explicit override) but also returns whether the resolved base
    equals ``HEAD``, using the value ``git_base.resolve_comparison_base``
    already computed. :func:`load_base_baseline` uses this so
    :func:`check_repo` does not have to re-derive the equality with its
    own ``git_commit_sha`` calls.
    """
    env = os.environ if environ is None else environ
    if _ci_is_enabled(env):
        base_env = {name: env.get(name, "") for name in CI_FORWARDED_ENV_VARS}
        return git_base.resolve_comparison_base(
            repo_root,
            env=base_env,
            default_candidates=(),
        )
    return git_base.resolve_comparison_base(repo_root, env=env)


def resolve_base_ref(
    repo_root: Path,
    explicit: str | None = None,
    environ: dict[str, str] | None = None,
) -> str | None:
    """Return the ref whose merge base with ``HEAD`` is the base, or ``None``.

    An explicit ref wins and is validated with :func:`git_ref_exists`;
    it is returned as given, not reduced to a merge base. Under
    ``CI=true`` the only candidates are ``GITHUB_BASE_SHA`` and the
    event base selected by ``GITHUB_EVENT_NAME``, and
    ``GITHUB_BASE_REF`` and the default-branch refs are withheld.
    Outside CI the ambient environment supplies ``PRE_COMMIT_FROM_REF``,
    ``GITHUB_BASE_SHA``, ``GITHUB_BASE_REF``, the event base, and the
    default-branch candidates. Every automatic candidate is reduced to
    its merge base with ``HEAD``. Returns ``None`` when nothing resolves.
    """
    if explicit is not None:
        return explicit if git_ref_exists(repo_root, explicit) else None

    base, _is_head = _resolve_base_ref_and_is_head(repo_root, environ)
    return base


def parse_baseline(raw: str, source: str) -> dict[str, Any]:
    """Parse a skillsaw baseline document from *raw* JSON text."""
    clean_source = sanitize_log_string(source)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as error:
        raise BaselineRatchetError(
            f"ERROR: invalid JSON in {clean_source}: {sanitize_log_string(error.msg)}"
        ) from error
    if not isinstance(data, dict):
        raise BaselineRatchetError(
            f"ERROR: {clean_source} must be a JSON object, not {type(data).__name__}"
        )
    violations = data.get("violations", [])
    if not isinstance(violations, list):
        raise BaselineRatchetError(
            f"ERROR: {clean_source} field 'violations' must be a list"
        )
    return data


def _ceiling_number(value: object, file_path: str, source: str) -> int:
    """Return *value* as an int, rejecting bools and non-integers."""
    if isinstance(value, bool) or not isinstance(value, int):
        clean_path = sanitize_log_string(file_path)
        clean_source = sanitize_log_string(source)
        raise BaselineRatchetError(
            f"ERROR: {clean_source} ceiling for {clean_path} has a non-integer value"
        )
    return value


def _normalize_file_path(file_path: str, source: str, label: str) -> str:
    """Return *file_path* normalized to a POSIX-style repo-relative path.

    Shared by :func:`ceiling_values` and :func:`non_ceiling_keys` so both
    index kinds reject the same absolute paths, drive letters, and ``..``
    segments, and collapse the same alternate spellings (``./AGENTS.md``,
    ``docs//vision.md``, Windows backslashes, a trailing separator) to one
    canonical form. *label* (e.g. ``"ceiling"`` or ``"non-ceiling entry"``)
    customizes the error message with the violation kind being validated.
    """
    clean_source = sanitize_log_string(source)
    clean_path = sanitize_log_string(file_path)
    raw_path = file_path.strip().replace("\\", "/")
    invalid = (
        raw_path.startswith("/")
        or re.match(r"^[a-zA-Z]:", raw_path) is not None
        or ".." in raw_path.split("/")
    )
    normalized_path = ""
    if not invalid:
        normalized_path = Path(os.path.normpath(raw_path)).as_posix()
        invalid = normalized_path == "." or normalized_path.startswith(("/", ".."))
    if invalid:
        raise BaselineRatchetError(
            f"ERROR: {clean_source} {label} for {clean_path} has an invalid file_path"
        )
    return normalized_path


def ceiling_values(
    data: dict[str, Any], source: str
) -> dict[tuple[str, str], list[int]]:
    """Index ceiling entries as ``(file_path, rule_id) -> [value]``.

    Each ``(file_path, rule_id)`` pair may appear at most once. A duplicate is
    rejected as ambiguous instead of being resolved by a tie-break rule, so
    every comparison sees one ceiling value per key.

    ``file_path`` must be a repo-relative path without parent directory (``..``)
    segments. It is normalized with ``os.path.normpath`` and converted to a
    POSIX-style string before it is used as part of the index key, so
    alternate representations of the same path (``./AGENTS.md``,
    ``docs//vision.md``, Windows backslashes) match the canonical form used
    elsewhere. Absolute paths and paths containing ``..`` segments are rejected.
    """
    index: dict[tuple[str, str], list[int]] = {}
    clean_source = sanitize_log_string(source)
    for entry in data.get("violations", []):
        if not isinstance(entry, dict):
            raise BaselineRatchetError(
                f"ERROR: {clean_source} violations must be JSON objects"
            )
        if entry.get("baseline_mode") != "ceiling":
            continue
        file_path = entry.get("file_path")
        rule_id = entry.get("rule_id")
        if not isinstance(file_path, str) or not file_path.strip():
            raise BaselineRatchetError(
                f"ERROR: {clean_source} ceiling entry is missing file_path"
            )
        clean_path = sanitize_log_string(file_path)
        if not isinstance(rule_id, str) or not rule_id:
            raise BaselineRatchetError(
                f"ERROR: {clean_source} ceiling for {clean_path} is missing rule_id"
            )
        if "value" not in entry:
            raise BaselineRatchetError(
                f"ERROR: {clean_source} ceiling for {clean_path} is missing a value"
            )
        number = _ceiling_number(entry["value"], file_path, source)
        normalized_path = _normalize_file_path(file_path, source, "ceiling")
        key = (normalized_path, rule_id)
        if key in index:
            clean_rule = sanitize_log_string(rule_id)
            raise BaselineRatchetError(
                f"ERROR: {clean_source} has more than one ceiling for "
                f"{clean_path} ({clean_rule}); each (file_path, rule_id) pair "
                "must appear at most once"
            )
        index[key] = [number]
    return index


def compare_ceilings(
    head: dict[str, Any],
    base: dict[str, Any],
    repo_root: Path | None = None,
    head_index: dict[tuple[str, str], list[int]] | None = None,
) -> list[str]:
    """Return diagnostics for ceiling regressions between *head* and *base*.

    An existing key's head value must be ``<=`` its base value. New
    ``(file_path, rule_id)`` keys present only in *head* are allowed.

    *head_index* may be supplied by a caller that already indexed *head* with
    :func:`ceiling_values`; otherwise it is built here. Duplicate keys are
    rejected by :func:`ceiling_values`, so each key has exactly one value and
    the comparison needs no tie-break rule.

    When *repo_root* is given, a base ceiling missing from *head* is rejected
    if its file still exists. If the file was deleted, dropping the ceiling is
    allowed. When *repo_root* is ``None``, dropped-ceiling detection is skipped
    because file existence cannot be verified; :func:`check_repo` always
    supplies the repository root.
    """
    diagnostics: list[str] = []
    if head_index is None:
        head_index = ceiling_values(head, "working tree")
    base_index = ceiling_values(base, "base branch")
    for key in sorted(head_index):
        file_path, _rule_id = key
        base_numbers = base_index.get(key)
        if not base_numbers:
            continue
        base_val = base_numbers[0]
        head_val = head_index[key][0]
        if head_val > base_val:
            clean_path = sanitize_log_string(file_path)
            diagnostics.append(
                "ERROR: .skillsaw-baseline.json ceiling for "
                f"{clean_path} increased from {base_val} to {head_val}. "
                "Baseline ceilings may only ratchet downwards or remain "
                "unchanged."
            )
    if repo_root is not None:
        for key in sorted(base_index):
            if key in head_index:
                continue
            file_path, rule_id = key
            if not os.path.lexists(repo_root / file_path):
                continue
            clean_path = sanitize_log_string(file_path)
            clean_rule = sanitize_log_string(rule_id)
            diagnostics.append(
                f"ERROR: .skillsaw-baseline.json ceiling for {clean_path} "
                f"({clean_rule}) was removed while the file still exists. "
                "Baseline ceilings may only ratchet downwards or remain "
                "unchanged, not be deleted."
            )
    return diagnostics


def non_ceiling_keys(
    data: dict[str, Any], source: str
) -> Counter[tuple[str, str, str]]:
    """Index non-ceiling baseline violations as ``(file_path, rule_id, identifier)`` counts.

    Entries with ``baseline_mode == "ceiling"`` are excluded; those are
    covered by :func:`ceiling_values`. ``file_path`` is normalized the same
    way as for ceiling entries (see :func:`_normalize_file_path`). A
    multiset (:class:`~collections.Counter`) tracks the count of each
    violation key so adding duplicate violation instances to an existing
    file is flagged as a new suppression.

    The third tuple element is a stable identifier: the entry's
    ``fingerprint`` if present and non-empty, falling back to ``message``
    only when ``fingerprint`` is omitted. Keying on ``fingerprint`` ensures
    that line number shifts and volatile message drift (e.g. token counts)
    from edits elsewhere in an existing file do not cause grandfathered
    violations to be misidentified as new suppressions.
    """
    clean_source = sanitize_log_string(source)
    keys: Counter[tuple[str, str, str]] = Counter()
    for entry in data.get("violations", []):
        if not isinstance(entry, dict):
            raise BaselineRatchetError(
                f"ERROR: {clean_source} violations must be JSON objects"
            )
        if entry.get("baseline_mode") == "ceiling":
            continue
        file_path = entry.get("file_path")
        rule_id = entry.get("rule_id")
        if not isinstance(file_path, str) or not file_path.strip():
            raise BaselineRatchetError(
                f"ERROR: {clean_source} non-ceiling entry is missing file_path"
            )
        clean_path = sanitize_log_string(file_path)
        if not isinstance(rule_id, str) or not rule_id:
            raise BaselineRatchetError(
                f"ERROR: {clean_source} non-ceiling entry for {clean_path} "
                "is missing rule_id"
            )
        message = entry.get("message")
        if not isinstance(message, str):
            raise BaselineRatchetError(
                f"ERROR: {clean_source} non-ceiling entry for {clean_path} "
                "is missing message"
            )
        fingerprint = entry.get("fingerprint")
        if fingerprint is not None and not isinstance(fingerprint, str):
            raise BaselineRatchetError(
                f"ERROR: {clean_source} non-ceiling entry for {clean_path} "
                "has non-string fingerprint"
            )
        identifier = (
            fingerprint
            if isinstance(fingerprint, str) and fingerprint.strip()
            else message
        )
        normalized_path = _normalize_file_path(file_path, source, "non-ceiling entry")
        keys[(normalized_path, rule_id, identifier)] += 1
    return keys


def git_tree_paths(repo_root: Path, ref: str) -> set[str]:
    """Return all tracked file paths in the tree at *ref*.

    Raises :class:`BaselineRatchetError` if git fails to inspect the tree at *ref*.
    """
    result = _git(repo_root, "ls-tree", "-r", "-z", "--name-only", ref)
    if result.returncode != 0:
        clean_ref = sanitize_log_string(ref)
        err = sanitize_log_string(result.stderr.strip() or "git command failed")
        raise BaselineRatchetError(
            f"ERROR: failed to inspect git tree at {clean_ref}: {err}"
        )
    return {p for p in result.stdout.split("\0") if p}


def git_path_exists_at_ref(
    repo_root: Path,
    ref: str,
    path: str,
    tree_paths: set[str] | None = None,
) -> bool:
    """Return True when *path* exists in the tree at *ref*.

    Checks case-insensitively with Unicode normalization so baseline
    suppressions cannot bypass the ratchet on existing files by varying
    path casing (e.g. ``agents.md`` vs ``AGENTS.md``).

    *ref* must already have been validated with :func:`git_ref_exists`.
    """
    result = _git(repo_root, "cat-file", "-e", f"{ref}:{path}")
    if result.returncode == 0:
        return True
    if tree_paths is None:
        tree_paths = git_tree_paths(repo_root, ref)
    target = unicodedata.normalize("NFC", path).casefold()
    return any(unicodedata.normalize("NFC", p).casefold() == target for p in tree_paths)


def compare_baseline_suppressions(
    head: dict[str, Any],
    base: dict[str, Any],
    repo_root: Path,
    base_git_ref: str | None,
    warnings: list[str] | None = None,
) -> list[str]:
    """Return diagnostics for new non-ceiling suppressions on existing files.

    A non-ceiling baseline entry present in *head* but absent from *base* is
    a new suppression. It is allowed only when its ``file_path`` did not
    exist in the tree at *base_git_ref* — i.e., the file is newly introduced
    by this change. A new suppression for a file that already existed on the
    base branch must be rejected: the underlying violation must be resolved,
    not grandfathered into the baseline.

    Base-branch file existence is checked case-insensitively with Unicode
    normalization so casing variations (e.g. ``agents.md`` vs ``AGENTS.md``)
    cannot bypass the ratchet on existing files.

    When *base_git_ref* is ``None`` (no local git ref is available for
    the base baseline), base-branch file existence cannot be checked for
    new suppressions because git tree objects are unavailable. In
    CI environments, this fails closed by returning an error diagnostic so
    shallow CI checkouts cannot bypass the ratchet. For offline local runs,
    the suppression check is skipped with a warning appended to *warnings* (if
    provided) rather than failing closed, avoiding disruption to offline
    developer workflows and pre-commit hooks when base history is absent.
    To enforce suppression verification locally, pass an explicit
    ``--base-ref`` pointing to a valid local git ref.
    """
    head_counts = non_ceiling_keys(head, "working tree")
    base_counts = non_ceiling_keys(base, "base branch")
    new_suppressions = head_counts - base_counts
    if not new_suppressions:
        return []

    if base_git_ref is None:
        if is_ci_environment():
            return [
                (
                    "ERROR: baseline ratchet failed: cannot verify new "
                    "non-ceiling baseline suppressions without a base git ref in CI"
                )
            ]
        if warnings is not None:
            warnings.append(
                "WARNING: baseline ratchet skipped suppression check: "
                "cannot verify new non-ceiling baseline suppressions without a base git ref. "
                "Local runs skip to avoid blocking offline commits; "
                "pass --base-ref <ref> to enforce locally, or rely on CI enforcement."
            )
        return []

    diagnostics: list[str] = []
    base_tree_paths: set[str] | None = None
    head_messages: dict[tuple[str, str, str], str] = {}
    for entry in head.get("violations", []):
        if not isinstance(entry, dict) or entry.get("baseline_mode") == "ceiling":
            continue
        fp = entry.get("file_path")
        rid = entry.get("rule_id")
        msg = entry.get("message")
        if isinstance(fp, str) and isinstance(rid, str) and isinstance(msg, str):
            try:
                norm_fp = _normalize_file_path(fp, "working tree", "non-ceiling entry")
            except BaselineRatchetError:
                continue
            fgp = entry.get("fingerprint")
            ident = fgp if isinstance(fgp, str) and fgp.strip() else msg
            key = (norm_fp, rid, ident)
            if key not in head_messages:
                head_messages[key] = msg

    for (file_path, rule_id, identifier), count in sorted(new_suppressions.items()):
        if (
            base_tree_paths is None
            and _git(
                repo_root, "cat-file", "-e", f"{base_git_ref}:{file_path}"
            ).returncode
            != 0
        ):
            base_tree_paths = git_tree_paths(repo_root, base_git_ref)
        if not git_path_exists_at_ref(
            repo_root, base_git_ref, file_path, tree_paths=base_tree_paths
        ):
            continue
        clean_path = sanitize_log_string(file_path)
        clean_rule = sanitize_log_string(rule_id)
        msg = head_messages.get((file_path, rule_id, identifier), identifier)
        clean_message = sanitize_log_string(msg)
        for _ in range(count):
            diagnostics.append(
                "ERROR: .skillsaw-baseline.json contains new non-ceiling "
                f"suppression for existing file {clean_path} ({clean_rule}): "
                f"{clean_message}. New violations in existing files must be "
                "resolved rather than suppressed in the baseline."
            )
    return diagnostics


def _agents_md_limit_entry(config: dict[str, Any]) -> tuple[bool, object]:
    """Return ``(present, value)`` for ``limits.agents-md`` in *config*.

    ``present`` distinguishes an absent key from a key whose value is not a
    valid limit, so callers can report the actual problem.
    """
    rules = config.get("rules")
    if not isinstance(rules, dict):
        return False, None
    context_budget = rules.get(CONTEXT_BUDGET_RULE_ID)
    if not isinstance(context_budget, dict):
        return False, None
    limits = context_budget.get("limits")
    if not isinstance(limits, dict):
        return False, None
    if AGENTS_MD_LIMIT_KEY not in limits:
        return False, None
    return True, limits[AGENTS_MD_LIMIT_KEY]


def agents_md_warn_limit(config: dict[str, Any]) -> int | None:
    """Return ``limits.agents-md``'s numeric warn limit from *config*.

    skillsaw accepts either an integer shorthand or a mapping with a ``warn``
    key for a context-budget category. Only the ``agents-md`` category is
    checked here; the mapping between other file paths and skillsaw categories
    is intentionally left to skillsaw itself.
    """
    _present, entry = _agents_md_limit_entry(config)
    if isinstance(entry, bool):
        return None
    if isinstance(entry, int):
        return entry
    if isinstance(entry, dict):
        warn = entry.get("warn")
        if isinstance(warn, int) and not isinstance(warn, bool):
            return warn
    return None


def load_skillsaw_config(repo_root: Path) -> dict[str, Any] | None:
    """Return the parsed ``.skillsaw.yaml`` config, or ``None`` if absent."""
    path = repo_root / SKILLSAW_CONFIG_RELATIVE_PATH
    if not path.is_file():
        return None
    try:
        import yaml
    except ImportError:
        raise BaselineRatchetError(
            "ERROR: PyYAML is required to read .skillsaw.yaml (pip install pyyaml)"
        ) from None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as error:
        raise BaselineRatchetError(
            f"ERROR: cannot read {SKILLSAW_CONFIG_RELATIVE_PATH} "
            f"({type(error).__name__})"
        ) from None
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as error:
        clean_error = sanitize_log_string(str(error))
        raise BaselineRatchetError(
            f"ERROR: invalid YAML in {SKILLSAW_CONFIG_RELATIVE_PATH}: {clean_error}"
        ) from error
    if not isinstance(data, dict):
        raise BaselineRatchetError(
            f"ERROR: {SKILLSAW_CONFIG_RELATIVE_PATH} must be a YAML mapping, "
            f"not {type(data).__name__}"
        )
    return data


def compare_warn_limits(
    head_index: dict[tuple[str, str], list[int]],
    config: dict[str, Any] | None,
) -> list[str]:
    """Return AGENTS.md warn-threshold parity diagnostics.

    When the working-tree baseline tracks the ``AGENTS.md`` context-budget
    ceiling, ``.skillsaw.yaml`` must exist and its ``agents-md`` warn limit
    must be numeric and ``<=`` the recorded ceiling. A missing config fails
    closed: otherwise deleting ``.skillsaw.yaml`` would silently disable the
    parity invariant.
    """
    agents_key = (AGENTS_MD_RELATIVE_PATH, CONTEXT_BUDGET_RULE_ID)
    if agents_key not in head_index:
        return []
    clean_path = sanitize_log_string(AGENTS_MD_RELATIVE_PATH)
    ceiling = head_index[agents_key][0]
    if config is None:
        return [
            (
                f"ERROR: {SKILLSAW_CONFIG_RELATIVE_PATH} is missing while the "
                f"working-tree baseline tracks the {clean_path} context-budget "
                "ceiling; the agents-md warn limit cannot be verified against "
                f"baseline ceiling ({ceiling})."
            )
        ]
    present, entry = _agents_md_limit_entry(config)
    warn = agents_md_warn_limit(config)
    if warn is None:
        if present:
            clean_entry = sanitize_log_string(repr(entry))
            return [
                (
                    "ERROR: .skillsaw.yaml context-budget warn limit for "
                    f"{clean_path} in "
                    f"rules.context-budget.limits.{AGENTS_MD_LIMIT_KEY} is not "
                    f"a numeric warn limit (found {clean_entry}). Configure an "
                    f"integer warn limit at or below baseline ceiling ({ceiling})."
                )
            ]
        return [
            (
                "ERROR: .skillsaw.yaml context-budget warn limit for "
                f"{clean_path} is missing from "
                f"rules.context-budget.limits.{AGENTS_MD_LIMIT_KEY}. Configure "
                f"a numeric warn limit at or below baseline ceiling ({ceiling})."
            )
        ]
    if warn > ceiling:
        return [
            (
                "ERROR: .skillsaw.yaml context-budget warn limit for "
                f"{clean_path} ({warn}) exceeds baseline ceiling ({ceiling}). "
                "Lower the warn limit in .skillsaw.yaml to match or precede "
                "the ceiling."
            )
        ]
    return []


def load_working_tree_baseline(repo_root: Path) -> dict[str, Any] | None:
    """Return the working-tree baseline, or ``None`` if the file is absent."""
    path = repo_root / BASELINE_RELATIVE_PATH
    if not path.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as error:
        raise BaselineRatchetError(
            f"ERROR: cannot read {BASELINE_RELATIVE_PATH} ({type(error).__name__})"
        ) from None
    return parse_baseline(raw, BASELINE_RELATIVE_PATH)


def load_base_baseline(
    repo_root: Path, explicit_ref: str | None = None
) -> tuple[str, dict[str, Any], str | None, bool] | None:
    """Return ``(source_label, baseline, base_git_ref, is_head)`` for the base.

    Returns ``None`` if no base source can be resolved. ``base_git_ref`` is
    the local git ref/commit the baseline was read from, usable with
    :func:`git_path_exists_at_ref` to check base-branch file existence.
    ``is_head`` is whether ``base_git_ref`` equals ``HEAD``, derived from
    the resolution this function already performed so :func:`check_repo`
    does not run its own ``git_commit_sha`` calls to recompute it.

    An explicit ``--base-ref`` that is missing or unsafe is an error, not a
    skip. Auto-detection resolves the comparison base from the event
    (in CI) or from the ambient environment (outside CI).
    """
    if explicit_ref is not None:
        if not is_safe_ref(explicit_ref):
            raise BaselineRatchetError(
                f"ERROR: invalid --base-ref {sanitize_log_string(explicit_ref)!r}"
            )
        if not git_ref_exists(repo_root, explicit_ref):
            raise BaselineRatchetError(
                f"ERROR: --base-ref {sanitize_log_string(explicit_ref)} not found"
            )
        mb = git_merge_base(repo_root, explicit_ref, "HEAD")
        target_ref = mb if mb is not None else explicit_ref
        is_head = git_commit_sha(repo_root, target_ref) == git_commit_sha(
            repo_root, "HEAD"
        )
        raw = git_show_file(repo_root, target_ref, BASELINE_RELATIVE_PATH)
        source = f"{target_ref}:{BASELINE_RELATIVE_PATH}"
        if raw is None:
            return source, {"violations": []}, target_ref, is_head
        return source, parse_baseline(raw, source), target_ref, is_head

    resolved, is_head = _resolve_base_ref_and_is_head(repo_root)
    if resolved is not None:
        mb = git_merge_base(repo_root, resolved, "HEAD")
        target_ref = mb if mb is not None else resolved
        if target_ref != resolved:
            # The second reduction landed somewhere other than what
            # resolve_comparison_base already evaluated against HEAD
            # (only possible when resolved is not an ancestor of HEAD);
            # re-derive is_head for target_ref rather than trusting a
            # value computed for a different commit.
            is_head = git_commit_sha(repo_root, target_ref) == git_commit_sha(
                repo_root, "HEAD"
            )
        raw = git_show_file(repo_root, target_ref, BASELINE_RELATIVE_PATH)
        source = f"{target_ref}:{BASELINE_RELATIVE_PATH}"
        if raw is None:
            return source, {"violations": []}, target_ref, is_head
        return source, parse_baseline(raw, source), target_ref, is_head

    return None


def check_repo(repo_root: Path, base_ref: str | None = None) -> tuple[int, list[str]]:
    """Compare the working-tree baseline against the resolved base.

    Returns ``(exit_code, messages)``. Exit 0 with a skip warning when no
    base source can be resolved outside CI. In CI, exit 1 if no base
    source can be resolved or if the resolved base equals ``HEAD``. Exit 0 with a validation message when every
    existing ceiling is less than or equal to its base value, no ceiling for
    an existing file was dropped, the tracked ``AGENTS.md`` context-budget
    warn limit is at or below its baseline ceiling, and no new non-ceiling
    suppression was added for a file that already existed on the base
    branch. Exit 1 on any of those regressions or on unreadable input.
    """
    try:
        head = load_working_tree_baseline(repo_root)
        loaded = load_base_baseline(repo_root, explicit_ref=base_ref)
    except BaselineRatchetError as error:
        return 1, [str(error)]

    if loaded is None:
        environ = os.environ
        if is_ci_environment():
            return 1, [build_ci_missing_base_message(repo_root, environ)]
        warning = (
            "WARNING: baseline ratchet skipped: could not resolve a "
            f"base-branch {BASELINE_RELATIVE_PATH}"
        )
        return 0, [warning]

    source, base, base_git_ref, is_head = loaded
    if is_ci_environment() and base_git_ref is not None:
        try:
            git_base.reject_self_comparison(
                repo_root,
                base_git_ref,
                is_head=is_head,
                is_ci=True,
                label="the comparison base",
            )
        except git_base.SelfComparisonError as error:
            return 1, [f"ERROR: baseline ratchet failed: {error}"]
    head_missing = head is None
    if head is None:
        head = {"violations": []}
    warnings: list[str] = []
    try:
        head_index = ceiling_values(head, "working tree")
        diagnostics = compare_ceilings(
            head, base, repo_root=repo_root, head_index=head_index
        )
        diagnostics += compare_warn_limits(head_index, load_skillsaw_config(repo_root))
        diagnostics += compare_baseline_suppressions(
            head, base, repo_root, base_git_ref, warnings=warnings
        )
        n_ceilings = sum(len(values) for values in head_index.values())
    except BaselineRatchetError as error:
        return 1, [str(error)]

    if diagnostics:
        return 1, diagnostics
    if head_missing:
        return 0, warnings + [
            (
                f"No {BASELINE_RELATIVE_PATH} in the working tree; all base "
                "ceilings belong to deleted files."
            )
        ]
    clean_source = sanitize_log_string(source)
    return 0, warnings + [
        f"Validated {n_ceilings} ceiling(s) against {clean_source}; none increased."
    ]


def main(argv: list[str] | None = None) -> int:
    """Compare the working-tree baseline against the resolved base ref."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help="positional file arguments are accepted and ignored for CLI compatibility with sibling check scripts",
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help=(
            "Git ref of the base branch (default: auto-detect). "
            "Pass explicitly to enforce non-ceiling suppression checks locally "
            "when running offline without a tracked base ref."
        ),
    )
    args = parser.parse_args(argv)
    exit_code, messages = check_repo(REPO_ROOT, base_ref=args.base_ref)
    stream = sys.stderr if exit_code else sys.stdout
    for message in messages:
        print(sanitize_log_string(message), file=stream)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
