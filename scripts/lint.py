#!/usr/bin/env python3
"""Thin wrapper around ``pre-commit`` for offline and CI lint runs.

Two pre-commit configurations share one hook set (ADR-0005,
``docs/decisions/0005-commit-hook-framework.md``). The gate
configuration, ``.pre-commit-config.yaml``, holds only ``repo: local``
hooks and obeys the gate invariant: ``pre-commit run --all-files``
against it passes with a fresh ``PRE_COMMIT_HOME`` when VCS access is
denied. The CI configuration, ``.github/pre-commit-ci.yaml``, holds
every hook that needs a VCS clone, the Go toolchain, or a
default-branch ref. This script runs both, one ``pre-commit run
--config <path>`` invocation per existing configuration, and adds only
three behaviours of its own:

* It exports ``ZIZMOR_NO_ONLINE_AUDITS=true`` while offline, so the
  ``zizmor`` hook skips audits that require network access.
* It replicates the previous script's default file-selection
  behaviour (changed files vs ``HEAD``, including unstaged edits)
  instead of ``pre-commit run``'s own default (staged files only).
* It forwards each configuration's output unchanged, then prints one
  ``[<config>] <N> passed, <M> skipped, <F> failed`` line counted from
  the hook status lines, because ``pre-commit run`` prints no totals
  and miscounting 50+ lines by hand is error-prone.

``--diff-profile [BASE]`` is unrelated to the hook set above: it
evaluates this diff's split-gate profile (ADR-0004,
``validator/internal/splitgate``) locally, the same decision CI's
split-gate job makes with ``ci/run.py profile``, which this flag
invokes directly. It prints ``profile=specification`` or
``profile=implementation`` and exits 0, or prints the classified path
table and exits 1 when the diff mixes Specification-class and
Implementation-class paths. BASE defaults to ``ci/run.py``'s own
comparison-base resolution: ``PROTOBOT_SPLIT_GATE_BASE``, then
``GITHUB_BASE_SHA`` (checked unconditionally), then — only when both
are unset and outside CI — the shared resolver's ``PRE_COMMIT_FROM_REF``,
``GITHUB_BASE_SHA`` (again), ``GITHUB_BASE_REF``, CI event fields,
and finally the default-branch candidates (``upstream/main``,
``origin/main``, ``main``; see ``scripts/git_base.py``).

``--check-non-closing [BASE]`` is likewise unrelated to the hook set:
it evaluates this branch's commit messages between BASE and ``HEAD``
for closing issue references, the same check CI's ``non-closing`` job
makes with ``ci/run.py non-closing``, which this flag invokes
directly and which resolves BASE the same way ``--diff-profile``
does. It prints ``non-closing: no closing references found`` and
exits 0, or prints one ``::error::`` line per violation and exits 1.

A missing ``.github/pre-commit-ci.yaml`` is merge skew — a branch that
predates the cutover — and counts as an empty configuration, so such a
branch still passes with the gate configuration alone. A missing gate
configuration is an error. ``--gate-only`` opts into that same
gate-alone scope on demand, for an offline sandbox that lacks VCS
egress and would otherwise fail the CI configuration's hook clones
(issue #1116).

Usage::

    python scripts/lint.py --all-files                 # every tracked file
    python scripts/lint.py --files a.py b.yaml         # specific files
    python scripts/lint.py                             # changed files vs HEAD
    python scripts/lint.py --check-parity              # validate configurations
    python scripts/lint.py --gate-only --files a.py    # gate configuration only
    python scripts/lint.py --online                    # allow zizmor's online audits
    python scripts/lint.py --online-if-ci              # --online when CI=true
    python scripts/lint.py --print-pre-commit-version  # pinned version
    python scripts/lint.py --print-fullsend-pre-commit-version  # Fullsend pin
    python scripts/lint.py --diff-profile [BASE]       # split-gate profile for this diff
    python scripts/lint.py --check-non-closing [BASE]  # closing references in commit messages

CI runs ``python3 scripts/lint.py --all-files --online-if-ci`` and
installs the pre-commit version that ``--print-pre-commit-version``
prints. Under ``CI=true``, that invocation reads no configuration and
needs no PyYAML; ``pre-commit`` validates the configurations itself.

Adding, removing, or reconfiguring a hook requires no change here —
edit the YAML files.
"""

from __future__ import annotations

import argparse
import codecs
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, NamedTuple

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / ".pre-commit-config.yaml"
CI_CONFIG_PATH = REPO_ROOT / ".github" / "pre-commit-ci.yaml"

# The pre-commit version this wrapper requires. CI installs exactly
# this version; it reads the value through --print-pre-commit-version.
# It deliberately differs from FULLSEND_PRE_COMMIT_VERSION below: CI
# and developers validate the full hook set on this newer release,
# while the gate-rehearsal job proves the gate configuration on the
# exact version Fullsend runs in its sandbox. Change either pin only
# with the other in mind.
PRE_COMMIT_VERSION = "4.6.2"

# The pre-commit version the Fullsend sandbox image ships and the
# Fullsend runner post-script installs when no executable resolves.
# gate-rehearsal installs this version, reading it through
# --print-fullsend-pre-commit-version. Its source of truth is
# PRECOMMIT_VERSION in Fullsend's images/sandbox/Containerfile; a
# Fullsend sandbox pre-commit change requires updating this constant.
FULLSEND_PRE_COMMIT_VERSION = "4.5.1"


# ── Environment helpers ─────────────────────────────────────────


def _ci_is_enabled() -> bool:
    """Return whether the environment explicitly enables online checks.

    ``ci_is_enabled`` is imported here, not at module import time, like
    ``_load_config``'s PyYAML import: deferring it means a bare import of
    ``ci`` does not have to resolve from this module's own directory when it is
    reached as ``scripts.lint`` rather than run directly -- it resolves instead
    via the entry script's base directory fallback (ADR-0005), not because
    deferring hides the import from the gate-invariant checker's scanner, which
    inspects a reached dependency's imports at every nesting depth.
    """
    try:
        from ci import ci_is_enabled
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.ci import ci_is_enabled
    return ci_is_enabled()


# ── Split gate ───────────────────────────────────────────────────


def _diff_profile(base: str) -> int:
    """Run the local split-gate diff-profile check against *base*.

    Delegates to ``ci/run.py profile`` as a subprocess rather than an
    import: ``ci/run.py`` inserts the repository root onto
    ``sys.path`` itself and imports the top-level ``ci`` package from
    there, but a plain ``import ci`` in this module would instead
    resolve to ``scripts/ci.py`` when this script runs directly
    (``python scripts/lint.py``, whose ``sys.path[0]`` is the
    ``scripts`` directory) — the same ``ci`` name collision
    ``_ci_is_enabled`` above already works around for
    ``scripts/ci.py`` itself. Shelling out sidesteps the collision
    entirely and matches how ``ci/Makefile`` invokes every other task.

    ``ci/run.py profile`` prints ``profile=specification`` or
    ``profile=implementation`` and exits 0 for a diff that does not mix
    Specification-class and Implementation-class paths, or prints the
    classified path table and a diagnostic naming the conflicting
    paths and exits 1 for a Mixed diff (ADR-0004,
    ``validator/internal/splitgate``). When *base* is non-empty it is
    forwarded as ``PROTOBOT_SPLIT_GATE_BASE``, which ``ci/run.py``'s
    comparison-base resolution treats as an explicit override; an
    empty *base* leaves that resolution to check ``GITHUB_BASE_SHA``
    unconditionally, then — only when both are unset and outside CI —
    fall through to the shared resolver's ``PRE_COMMIT_FROM_REF``,
    ``GITHUB_BASE_SHA`` (again), ``GITHUB_BASE_REF``, CI event fields,
    and finally the default-branch candidates (``upstream/main``,
    ``origin/main``, ``main``; see ``scripts/git_base.py``).
    ``ci/run.py`` reports its own diagnostics on stderr and stdout,
    which this process inherits unchanged.
    """
    env = os.environ.copy()
    if base:
        env["PROTOBOT_SPLIT_GATE_BASE"] = base
    else:
        env.pop("PROTOBOT_SPLIT_GATE_BASE", None)
    try:
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "ci" / "run.py"), "profile"],
            cwd=str(REPO_ROOT),
            env=env,
            check=False,
        ).returncode
    except OSError as error:
        print(f"ERROR: cannot run ci/run.py profile: {error}", file=sys.stderr)
        return 1


# ── Non-closing references ──────────────────────────────────────


def _check_non_closing(base: str) -> int:
    """Run the local non-closing references check against *base*.

    Delegates to ``ci/run.py non-closing`` as a subprocess, mirroring
    ``_diff_profile`` above, for the same reason: a plain ``import ci``
    in this module resolves to ``scripts/ci.py`` when this script runs
    directly, not the top-level ``ci`` package ``ci/run.py`` imports
    from the repository root it inserts onto ``sys.path`` itself.
    Shelling out sidesteps that collision entirely.

    ``ci/run.py non-closing`` scans the commit messages between *base*
    and ``HEAD`` (outside a pull-request or merge-group event it skips
    the pull-request title and body, which do not exist locally) for
    GitHub's closing keywords followed by an issue reference, printing
    one ``::error::`` line per violation and exiting 1, or printing
    "non-closing: no closing references found" and exiting 0. When
    *base* is non-empty it is forwarded as ``PROTOBOT_SPLIT_GATE_BASE``,
    which ``ci/run.py``'s comparison-base resolution treats as an
    explicit override; an empty *base* leaves that resolution to check
    ``GITHUB_BASE_SHA`` unconditionally, then -- only when both are
    unset and outside CI -- fall through to the shared resolver's
    ``PRE_COMMIT_FROM_REF``, ``GITHUB_BASE_SHA`` (again),
    ``GITHUB_BASE_REF``, CI event fields, and finally the
    default-branch candidates (``upstream/main``, ``origin/main``,
    ``main``; see ``scripts/git_base.py``). ``ci/run.py`` reports its
    own diagnostics on stderr and stdout, which this process inherits
    unchanged.
    """
    env = os.environ.copy()
    if base:
        env["PROTOBOT_SPLIT_GATE_BASE"] = base
    else:
        env.pop("PROTOBOT_SPLIT_GATE_BASE", None)
    try:
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "ci" / "run.py"), "non-closing"],
            cwd=str(REPO_ROOT),
            env=env,
            check=False,
        ).returncode
    except OSError as error:
        print(f"ERROR: cannot run ci/run.py non-closing: {error}", file=sys.stderr)
        return 1


# ── Config helpers ──────────────────────────────────────────────


def _existing_config_paths(*, gate_only: bool = False) -> list[Path]:
    """Return the existing configurations, gate first.

    The gate and CI configurations together hold the hook set
    (ADR-0005). A missing CI configuration is merge skew — a branch
    that predates the cutover — and counts as an empty configuration,
    so only the gate runs; ``main`` reports a missing gate
    configuration as an error.

    When *gate_only* is set (``--gate-only``), the CI configuration is
    omitted even when it exists, so an offline sandbox that lacks VCS
    egress can report gate hook counts without the CI configuration's
    guaranteed clone failures (issue #1116).
    """
    paths = (CONFIG_PATH,) if gate_only else (CONFIG_PATH, CI_CONFIG_PATH)
    return [path for path in paths if path.exists()]


def _load_config(path: Path) -> dict[str, Any]:
    """Parse one pre-commit configuration file.

    PyYAML is imported here, not at module import time, so paths that
    read no configuration (``--print-pre-commit-version``,
    ``--print-fullsend-pre-commit-version``, ``--all-files``, and
    ``--files``) run without PyYAML. ``--check-parity`` reads both
    configurations to compare shared hooks' triggers
    (``_check_hook_trigger_parity``), but only once every existing
    configuration has already validated through ``pre-commit
    validate-config``; a validation failure returns before PyYAML is
    needed. An absent file is an empty configuration — merge skew for
    the CI configuration; any other read error propagates.
    """
    if not path.exists():
        return {}
    try:
        import yaml
    except ImportError:
        sys.exit(
            "ERROR: PyYAML is required but not installed.\n"
            "       Install with:  pip install pyyaml"
        )
    with open(path) as fh:
        return yaml.safe_load(fh) or {}


def _load_each_config(*, gate_only: bool = False) -> list[tuple[Path, dict[str, Any]]]:
    """Load every existing configuration once, gate first."""
    return [
        (path, _load_config(path))
        for path in _existing_config_paths(gate_only=gate_only)
    ]


def _relative(path: Path) -> str:
    """Return *path* relative to the repository root, or as given."""
    try:
        return str(path.relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


def _as_list(value: object) -> list[dict[str, Any]]:
    """Return mapping items in *value*, treating a non-list as empty.

    ``dict.get(key, default)`` returns *default* only when *key* is
    absent. A YAML null value (``key: null``, ``key: ~``, or an empty
    value) populates the key with ``None`` instead, so a caller
    iterating the raw ``.get`` result crashes with ``TypeError:
    'NoneType' object is not iterable``. A malformed YAML list item
    (such as a null entry ``- null`` or a scalar) similarly crashes
    callers expecting mapping elements with ``AttributeError: 'NoneType'
    object has no attribute 'get'``. Routing the result through this
    helper normalizes missing-key, null-value, and non-mapping list
    elements to empty lists without adding branching to the caller.
    """
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _any_always_run(config: dict[str, Any]) -> bool:
    """Return True when any configured hook is marked ``always_run``."""
    for repo in _as_list(config.get("repos")):
        for hook in _as_list(repo.get("hooks")):
            if hook.get("always_run"):
                return True
    return False


# ── File selection ──────────────────────────────────────────────


def _changed_files() -> list[str]:
    """Return paths changed in the working tree relative to ``HEAD``.

    This differs from ``pre-commit run``'s own default scope (staged
    files only, via ``git diff --staged``): it also covers unstaged
    edits, matching the previous ``scripts/lint.py`` offline engine's
    default so routine incremental runs keep seeing in-progress edits.
    Deleted paths are excluded (``--diff-filter=ACMR``) because hooks
    that take filenames cannot act on a path that no longer exists;
    hooks that must still react to deletions declare ``always_run``
    in ``.pre-commit-config.yaml``, which ``pre-commit`` honours
    independently of the file list passed here.
    """
    result = subprocess.run(
        ["git", "diff", "--name-only", "--diff-filter=ACMR", "HEAD"],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.strip()
        sys.exit(
            f"ERROR: git diff --name-only HEAD exited {result.returncode}"
            + (f": {stderr}" if stderr else "")
        )
    return [
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip() and (REPO_ROOT / line.strip()).is_file()
    ]


# ── Entrypoint ───────────────────────────────────────────────────


def _pre_commit_run_command(path: Path, scope_args: list[str]) -> list[str]:
    """Return the ``pre-commit run`` argv that runs *path*."""
    return ["pre-commit", "run", "--config", str(path), *scope_args]


# A hook status line ends in its terminal state: ``<hook>....Passed``,
# ``<hook>....(no files to check)Skipped``, ``<hook>....Failed``.
# ANSI colour codes are stripped before matching.
_ANSI_PATTERN = re.compile(r"\x1b\[[0-9;]*m")
_STATUS_LINE_PATTERN = re.compile(r"^\S.*?\.{2,}(?:\(.*\))?(Passed|Skipped|Failed)$")


class _HookCounts:
    """Running totals of hook terminal states in ``pre-commit run`` output."""

    def __init__(self) -> None:
        self.passed = 0
        self.skipped = 0
        self.failed = 0

    def add_line(self, line: str) -> None:
        """Count *line* when it is a hook status line; ignore it otherwise."""
        match = _STATUS_LINE_PATTERN.match(_ANSI_PATTERN.sub("", line).rstrip())
        if match is None:
            return
        state = match.group(1).lower()
        setattr(self, state, getattr(self, state) + 1)

    def summary(self, path: Path) -> str:
        """Return the aggregate line for the configuration at *path*."""
        return (
            f"[{_relative(path)}] {self.passed} passed, "
            f"{self.skipped} skipped, {self.failed} failed"
        )


def _child_env() -> dict[str, str]:
    """Return the environment for a ``pre-commit`` child whose stdout is a pipe.

    A piped child would drop colour and fall back to 80 columns. When
    this process writes to a terminal, ask for colour and pass the
    terminal's width, unless the caller already set either. Setting
    ``COLUMNS`` does not change pre-commit's own hook-name column
    width: ``pre_commit.commands.run._compute_cols`` derives it solely
    from hook name lengths and fixed constants, ignoring ``COLUMNS``.
    Child tools invoked by a hook may still read ``COLUMNS`` from the
    environment to size their own output, which is why it is set here.
    """
    env = dict(os.environ)
    if sys.stdout.isatty():
        env.setdefault("PRE_COMMIT_COLOR", "always")
        env.setdefault("COLUMNS", str(shutil.get_terminal_size().columns))
    return env


def _forward_and_count(read_fd: int, counts: _HookCounts) -> None:
    """Forward each chunk from *read_fd* to stdout as it arrives and tally it.

    Reads raw, unbuffered chunks with ``os.read`` instead of iterating
    lines over a text-mode stream. ``pre-commit`` writes a hook's name
    and dot padding without a trailing newline before the hook runs,
    then writes the outcome and a newline only once the hook finishes.
    Line iteration (``for line in reader:``) blocks until that trailing
    newline arrives, so a running hook's name never appears until it is
    already done. Writing each chunk to stdout immediately keeps that
    in-progress prefix visible. An incremental UTF-8 decoder carries
    any multi-byte sequence split across a chunk boundary into the next
    chunk instead of replacing it early. Complete lines are tallied
    into *counts* as they are found; a trailing partial line with no
    newline is tallied once at EOF.

    Lines are split solely on ``\n``. ``pre-commit`` itself only ever
    emits ``\n``-terminated lines, so the universal-newlines
    translation (``\r``, ``\r\n`` to ``\n``) that a text-mode stream
    (``os.fdopen(read_fd, "r")``) would apply is intentionally not
    replicated here. A hook that prints a bare ``\r`` to redraw a
    progress line in place would not have that carriage return treated
    as a line break, and ``_STATUS_LINE_PATTERN`` (anchored at ``^``)
    would not match the redrawn line until the next ``\n`` arrives.
    """
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    buffer = ""
    try:
        while True:
            chunk = os.read(read_fd, 4096)
            text = decoder.decode(chunk, final=not chunk)
            if text:
                sys.stdout.write(text)
                sys.stdout.flush()
                buffer += text
                *complete_lines, buffer = buffer.split("\n")
                for line in complete_lines:
                    counts.add_line(line + "\n")
            if not chunk:
                break
        if buffer:
            counts.add_line(buffer)
    finally:
        os.close(read_fd)


def _run_pre_commit(argv: list[str], counts: _HookCounts | None = None) -> int | None:
    """Run one ``pre-commit`` command and return its exit code.

    Returns None when the ``pre-commit`` binary cannot run — for
    example it is not installed (``OSError``). The caller reports
    that failure once per wrapper run, not once per configuration.
    Without *counts*, the child inherits this process's streams. With
    *counts*, the child's stdout goes through a pipe that a reader
    thread forwards unbuffered as chunks arrive, so long runs still
    show live progress, and tallies into *counts*; stderr stays
    inherited and the exit code is unchanged.
    """
    if counts is None:
        try:
            return subprocess.run(argv, cwd=str(REPO_ROOT), check=False).returncode
        except OSError:
            return None
    read_fd, write_fd = os.pipe()
    reader = threading.Thread(target=_forward_and_count, args=(read_fd, counts))
    reader.start()
    try:
        return subprocess.run(
            argv,
            cwd=str(REPO_ROOT),
            check=False,
            stdout=write_fd,
            env=_child_env(),
        ).returncode
    except OSError:
        return None
    finally:
        os.close(write_fd)
        reader.join()


def _report_missing_pre_commit() -> None:
    """Report, once, that the ``pre-commit`` binary could not run."""
    print(
        "ERROR: cannot run pre-commit. Install the pinned version "
        f"{PRE_COMMIT_VERSION}; `scripts/lint.py --print-pre-commit-version` "
        "prints it.",
        file=sys.stderr,
    )


def _run_each_config(paths: list[Path], scope_args: list[str]) -> int:
    """Run ``pre-commit run`` once per configuration and wait for it.

    Every configuration runs even when an earlier one fails or could
    not launch, so one failing configuration cannot hide another's
    findings. After each configuration that launched, one stdout line
    gives its passed, skipped, and failed hook counts. When any
    configuration fails, one stderr line names every failing
    configuration — launch failures included — because the exit code
    alone cannot say which one failed. Returns 1 when
    any configuration could not launch, the first non-zero exit code
    when hooks failed, or 0 when every configuration passes.
    """
    first_rc = 0
    launch_failed = False
    launch_error_reported = False
    failed: list[Path] = []
    for path in paths:
        counts = _HookCounts()
        rc = _run_pre_commit(_pre_commit_run_command(path, scope_args), counts)
        if rc is not None:
            print(counts.summary(path), flush=True)
        if rc is None:
            # The binary could not launch. Report that once, record
            # the configuration as failed, and keep going so the
            # remaining configurations still run.
            if not launch_error_reported:
                _report_missing_pre_commit()
                launch_error_reported = True
            launch_failed = True
            failed.append(path)
            continue
        if rc != 0:
            if first_rc == 0:
                first_rc = rc
            failed.append(path)
    if failed:
        listing = ", ".join(_relative(path) for path in failed)
        print(f"ERROR: these configurations failed: {listing}", file=sys.stderr)
    if launch_failed:
        return 1
    return first_rc


_STAGE_MIGRATIONS = {
    "commit": "pre-commit",
    "push": "pre-push",
    "merge-commit": "pre-merge-commit",
}


def _normalize_stage(stage: str) -> str:
    """Map a legacy pre-commit stage alias to its canonical name.

    Pre-commit's own ``clientlib._STAGES``/``transform_stage`` migrate
    ``commit`` -> ``pre-commit``, ``push`` -> ``pre-push``, and
    ``merge-commit`` -> ``pre-merge-commit`` at runtime, so the two
    spellings are execution-equivalent. *stage* is returned unchanged
    when it is not one of these legacy aliases.
    """
    return _STAGE_MIGRATIONS.get(stage, stage)


class _HookTriggers(NamedTuple):
    """One hook's normalized execution-trigger attributes.

    ``files`` and ``exclude`` are strings; pre-commit's own patterns
    are strings, not lists. ``types``, ``types_or``, ``exclude_types``,
    and ``stages`` are sorted tuples so comparison and hashing do not
    depend on YAML list order. ``always_run`` is a bool.
    """

    files: str
    exclude: str
    types: tuple[str, ...]
    types_or: tuple[str, ...]
    exclude_types: tuple[str, ...]
    always_run: bool
    stages: tuple[str, ...]


def _hook_triggers(config: dict[str, Any]) -> dict[str, _HookTriggers]:
    """Map each hook ID in *config* to its normalized trigger attributes.

    Hook execution is governed by ``files``, ``exclude``, ``types``,
    ``types_or``, ``exclude_types``, ``always_run``, and ``stages``.
    An omitted ``files`` key normalizes to the empty string,
    pre-commit's effective default when the key is absent, so an
    explicit empty pattern and an omitted key compare equal. An
    omitted ``exclude`` key instead normalizes to pre-commit's own
    default, ``r"^$"`` (matches nothing, excluding no files), which is
    distinct from an explicit ``exclude: ""`` (matches every path,
    excluding all files); the two are distinguished by key presence,
    not truthiness. An omitted ``types`` key normalizes to
    pre-commit's own default, ``("file",)``; an explicit ``types: []``
    normalizes to ``()`` instead, since an empty list is a real (if
    unusual) configuration distinct from an omitted key. Omitted
    ``types_or``/``exclude_types`` normalize to ``()``, which is also
    what an explicit empty list normalizes to, since both have the
    same effective behavior; an omitted ``always_run`` normalizes to
    ``False``. Both an omitted ``stages`` key and an explicit empty
    ``stages: []`` inherit the configuration's top-level
    ``default_stages`` (pre-commit's own ``hook.stages or
    config.default_stages`` inheritance rule), which itself normalizes
    to ``()`` when absent. Legacy stage aliases (``commit``, ``push``,
    ``merge-commit``) are migrated to their canonical names
    (``pre-commit``, ``pre-push``, ``pre-merge-commit``) before
    sorting, mirroring pre-commit's own static migration, so a
    configuration using a legacy alias and one using the canonical
    name compare equal. ``types``, ``types_or``, ``exclude_types``,
    and ``stages`` sort so list order never causes a false mismatch.
    """
    config_default_stages = tuple(
        sorted(
            _normalize_stage(stage) for stage in (config.get("default_stages") or ())
        )
    )
    triggers: dict[str, _HookTriggers] = {}
    for repo in _as_list(config.get("repos")):
        for hook in _as_list(repo.get("hooks")):
            hook_id = hook.get("id")
            if hook_id is None:
                continue
            triggers[hook_id] = _HookTriggers(
                files=hook.get("files") or "",
                exclude=((hook.get("exclude") or "") if "exclude" in hook else r"^$"),
                types=(tuple(sorted(hook["types"])) if "types" in hook else ("file",)),
                types_or=tuple(sorted(hook.get("types_or") or ())),
                exclude_types=tuple(sorted(hook.get("exclude_types") or ())),
                always_run=bool(hook.get("always_run") or False),
                stages=(
                    tuple(sorted(_normalize_stage(stage) for stage in hook["stages"]))
                    if hook.get("stages")
                    else config_default_stages
                ),
            )
    return triggers


def _check_hook_trigger_parity(configs: list[tuple[Path, dict[str, Any]]]) -> int:
    """Compare shared hooks' execution triggers across *configs*.

    Only hook IDs present in every loaded configuration are compared;
    a hook present in only one configuration is ignored here (it is
    not shared, so there is nothing to diverge). Every field of
    ``_HookTriggers`` (``files``, ``exclude``, ``types``, ``types_or``,
    ``exclude_types``, ``always_run``, and ``stages``) is compared, so
    a hook that diverges only in an execution filter attribute (e.g.
    ``always_run: true`` in one configuration but not the other) fails
    parity even though its ``files``/``exclude`` patterns match. Prints
    one line per mismatched field and returns 1 when any mismatch is
    found, else 0. Fewer than two configurations means nothing to
    compare.
    """
    if len(configs) < 2:
        return 0
    rc = 0
    base_path, base_config = configs[0]
    base_triggers = _hook_triggers(base_config)
    for other_path, other_config in configs[1:]:
        other_triggers = _hook_triggers(other_config)
        for hook_id in sorted(set(base_triggers) & set(other_triggers)):
            base_hook = base_triggers[hook_id]
            other_hook = other_triggers[hook_id]
            for field in _HookTriggers._fields:
                base_value = getattr(base_hook, field)
                other_value = getattr(other_hook, field)
                if base_value != other_value:
                    print(
                        f"PARITY CHECK FAILED: hook '{hook_id}' {field} "
                        f"mismatch: {_relative(base_path)} "
                        f"('{base_value}') != {_relative(other_path)} "
                        f"('{other_value}')",
                        file=sys.stderr,
                    )
                    rc = 1
    return rc


def _check_top_level_filter_parity(configs: list[tuple[Path, dict[str, Any]]]) -> int:
    """Compare each configuration's top-level ``files``/``exclude`` filters.

    Top-level ``files`` and ``exclude`` (``pre_commit.clientlib.CONFIG_SCHEMA``,
    ``pre_commit.commands.run``) are repository-wide file filters evaluated
    before any individual hook's own ``files``/``exclude`` regexes. They
    normalize the same way as a hook's triggers (``_hook_triggers``): an
    omitted ``files`` key normalizes to the empty string, pre-commit's
    effective default, so an explicit empty pattern and an omitted key
    compare equal. An omitted ``exclude`` key instead normalizes to
    pre-commit's own default, ``r"^$"`` (matches nothing), which is
    distinct from an explicit ``exclude: ""`` (matches every path); the
    two are distinguished by key presence, not truthiness. Prints one
    line per mismatched field and returns 1 when any mismatch is found,
    else 0. Fewer than two configurations means nothing to compare.
    """
    if len(configs) < 2:
        return 0
    rc = 0
    base_path, base_config = configs[0]
    base_files = base_config.get("files") or ""
    base_exclude = (
        (base_config.get("exclude") or "") if "exclude" in base_config else r"^$"
    )
    for other_path, other_config in configs[1:]:
        other_files = other_config.get("files") or ""
        other_exclude = (
            (other_config.get("exclude") or "") if "exclude" in other_config else r"^$"
        )
        if base_files != other_files:
            print(
                f"PARITY CHECK FAILED: top-level files mismatch: "
                f"{_relative(base_path)} ('{base_files}') != "
                f"{_relative(other_path)} ('{other_files}')",
                file=sys.stderr,
            )
            rc = 1
        if base_exclude != other_exclude:
            print(
                f"PARITY CHECK FAILED: top-level exclude mismatch: "
                f"{_relative(base_path)} ('{base_exclude}') != "
                f"{_relative(other_path)} ('{other_exclude}')",
                file=sys.stderr,
            )
            rc = 1
    return rc


def _check_parity() -> int:
    """Validate every existing configuration without running hooks.

    ``pre-commit validate-config`` runs once per existing
    configuration; an absent CI configuration is merge skew and is
    skipped. Once every existing configuration validates, the gate and
    CI configurations load (``_load_each_config``) so shared hooks'
    execution triggers (``files``, ``exclude``, ``types``,
    ``types_or``, ``exclude_types``, ``always_run``, and ``stages``)
    can be compared (``_check_hook_trigger_parity``) and each
    configuration's top-level ``files``/``exclude`` filters can be
    compared (``_check_top_level_filter_parity``); a divergent hook
    trigger or top-level filter fails parity even though both files
    are independently valid pre-commit configurations. On success one
    line names every configuration and states that it is valid.
    """
    paths = _existing_config_paths()
    first_rc = 0
    for path in paths:
        rc = _run_pre_commit(["pre-commit", "validate-config", str(path)])
        if rc is None:
            _report_missing_pre_commit()
            return 1
        if rc != 0 and first_rc == 0:
            first_rc = rc
    if first_rc != 0:
        return first_rc
    configs = _load_each_config()
    trigger_rc = _check_hook_trigger_parity(configs)
    if trigger_rc != 0:
        return trigger_rc
    filter_rc = _check_top_level_filter_parity(configs)
    if filter_rc != 0:
        return filter_rc
    listing = ", ".join(_relative(path) for path in paths)
    print(f"PARITY CHECK PASSED: {listing} valid.")
    return 0


def _bare_scope_args(*, gate_only: bool = False) -> list[str] | None:
    """Return bare mode's scope arguments, or None when nothing runs.

    ``["--files", *changed]`` normally; when no file changed, the
    configurations decide: with no ``always_run`` hook in any of them
    there is nothing to check, and any ``always_run`` hook keeps every
    configuration running with ``--files`` and no file arguments
    (``pre-commit`` honours ``always_run`` itself). Reading the
    configurations for that decision is the only config read bare
    mode performs. *gate_only* narrows that decision to the gate
    configuration alone, matching the configurations ``main`` runs.
    """
    changed = _changed_files()
    if not changed:
        configs = _load_each_config(gate_only=gate_only)
        if not any(_any_always_run(config) for _, config in configs):
            print("No files to check.")
            return None
    return ["--files", *changed]


def _scope_args(args: argparse.Namespace) -> list[str] | None:
    """Return the scope arguments shared by every ``run`` invocation.

    None means there is nothing to run (bare mode, no changed files,
    no ``always_run`` hook anywhere).
    """
    if args.all_files:
        return ["--all-files"]
    if args.files:
        return ["--files", *args.files]
    return _bare_scope_args(gate_only=args.gate_only)


def _reject_combined_mode_flags(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> None:
    """Error out on mode-flag combinations ``main`` does not support.

    ``--print-pre-commit-version`` and
    ``--print-fullsend-pre-commit-version`` each print one value and
    exit; combining either with any scope or mode flag
    (``--check-parity``, ``--all-files``, ``--files``, ``--gate-only``)
    is rejected rather than silently ignored. ``--gate-only`` and
    ``--check-parity`` conflict for a different reason:
    ``--check-parity`` always compares both configurations, so
    narrowing the scope to one makes no sense. ``--diff-profile`` and
    ``--check-non-closing`` each evaluate one diff property and exit
    without running hooks, so combining either with ``--gate-only`` is
    also rejected.
    """
    scope_or_mode = any(
        (
            args.check_parity,
            args.all_files,
            bool(args.files),
            args.gate_only,
        )
    )
    if args.print_pre_commit_version and scope_or_mode:
        parser.error(
            "--print-pre-commit-version cannot be combined with "
            "--check-parity, --all-files, --files, or --gate-only"
        )
    if args.print_fullsend_pre_commit_version and scope_or_mode:
        parser.error(
            "--print-fullsend-pre-commit-version cannot be combined with "
            "--check-parity, --all-files, --files, or --gate-only"
        )
    _reject_gate_only_combination(args, parser)


def _reject_gate_only_combination(
    args: argparse.Namespace, parser: argparse.ArgumentParser
) -> None:
    """Error out when ``--gate-only`` combines with a mode it cannot narrow.

    ``--check-parity`` always compares both configurations, so narrowing
    the scope to one makes no sense. ``--diff-profile`` and
    ``--check-non-closing`` each evaluate one diff property and exit
    without running hooks, so combining either with ``--gate-only`` is
    also rejected. Looping over the flag/name pairs, rather than one
    ``if`` per flag, keeps this check from adding a branch to
    ``_reject_combined_mode_flags`` itself for each new evaluator mode
    (AGENTS.md Rule 2's complexity ceiling).
    """
    if not args.gate_only:
        return
    for is_set, flag_name in (
        (args.check_parity, "--check-parity"),
        (args.diff_profile is not None, "--diff-profile"),
        (args.check_non_closing is not None, "--check-non-closing"),
    ):
        if is_set:
            parser.error(f"--gate-only cannot be combined with {flag_name}")


def _maybe_print_pinned_version(args: argparse.Namespace) -> int | None:
    """Print a requested pinned version and return its exit code, or None.

    Handles ``--print-pre-commit-version`` and
    ``--print-fullsend-pre-commit-version`` together so ``main`` carries
    only one check for the combined outcome, not one per flag (AGENTS.md
    Rule 2's complexity ceiling).
    """
    if args.print_pre_commit_version:
        print(PRE_COMMIT_VERSION)
        return 0
    if args.print_fullsend_pre_commit_version:
        print(FULLSEND_PRE_COMMIT_VERSION)
        return 0
    return None


def _exclusive_mode_count(args: argparse.Namespace) -> int:
    """Return how many of the mutually exclusive run modes *args* selects.

    ``--check-parity``, ``--all-files``, ``--files``,
    ``--print-pre-commit-version``, ``--print-fullsend-pre-commit-version``,
    ``--diff-profile``, and ``--check-non-closing`` each select a
    distinct run mode; ``main`` rejects more than one. Built as a
    list-and-``sum`` rather than a chained ``or`` of per-pair
    comparisons so a new mode flag adds no branch to ``main`` itself
    (AGENTS.md Rule 2's complexity ceiling).
    """
    return sum(
        (
            args.check_parity,
            args.all_files,
            bool(args.files),
            args.print_pre_commit_version,
            args.print_fullsend_pre_commit_version,
            args.diff_profile is not None,
            args.check_non_closing is not None,
        )
    )


def _maybe_run_diff_evaluator(args: argparse.Namespace) -> int | None:
    """Run a requested diff-evaluator mode and return its exit code, or None.

    ``--diff-profile`` and ``--check-non-closing`` each evaluate one
    diff property and exit without running any hooks;
    ``_exclusive_mode_count`` already rejects combining them, so at
    most one of the two checks below ever fires. Handling both here,
    rather than one ``if`` per flag in ``main``, keeps this dispatch
    from adding a branch to ``main`` itself for each new evaluator mode
    (AGENTS.md Rule 2's complexity ceiling).
    """
    if args.diff_profile is not None:
        return _diff_profile(args.diff_profile)
    if args.check_non_closing is not None:
        return _check_non_closing(args.check_non_closing)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--all-files",
        action="store_true",
        help="check all tracked files (passed through to `pre-commit run --all-files`)",
    )
    scope.add_argument(
        "--files",
        nargs="+",
        metavar="FILE",
        help="check only these files (passed through to `pre-commit run --files`)",
    )
    parser.add_argument(
        "--check-parity",
        action="store_true",
        help=(
            "validate both pre-commit configurations (.pre-commit-config.yaml "
            "and .github/pre-commit-ci.yaml; a missing CI configuration is "
            "merge skew and is skipped) and compare shared hooks' execution "
            "triggers (files, exclude, types, types_or, exclude_types, "
            "always_run, stages) between them, without running any hooks"
        ),
    )
    parser.add_argument(
        "--gate-only",
        action="store_true",
        help=(
            "run only the gate configuration (.pre-commit-config.yaml) and "
            "skip the CI configuration (.github/pre-commit-ci.yaml), for an "
            "offline sandbox that lacks VCS egress"
        ),
    )
    online_group = parser.add_mutually_exclusive_group()
    online_group.add_argument(
        "--online",
        action="store_true",
        help=(
            "allow zizmor's online audits (offline runs set "
            "ZIZMOR_NO_ONLINE_AUDITS=true)"
        ),
    )
    online_group.add_argument(
        "--online-if-ci",
        action="store_true",
        help="behave as --online only when CI=true",
    )
    parser.add_argument(
        "--print-pre-commit-version",
        action="store_true",
        help="print the pinned pre-commit version and exit; CI installs it",
    )
    parser.add_argument(
        "--print-fullsend-pre-commit-version",
        action="store_true",
        help=(
            "print the pre-commit version the Fullsend sandbox ships and "
            "gate-rehearsal installs, and exit"
        ),
    )
    parser.add_argument(
        "--diff-profile",
        nargs="?",
        const="",
        default=None,
        metavar="BASE",
        help=(
            "evaluate this diff's split-gate profile against BASE (default: "
            "ci/run.py's own comparison-base resolution -- "
            "PROTOBOT_SPLIT_GATE_BASE, then GITHUB_BASE_SHA, then outside CI "
            "the shared resolver's PRE_COMMIT_FROM_REF, GITHUB_BASE_SHA, "
            "GITHUB_BASE_REF, CI event fields, and finally upstream/main, "
            "origin/main, or main) and exit; prints 'profile=specification' or "
            "'profile=implementation' and exits 0, or prints the classified path "
            "table and exits 1 when the diff mixes Specification-class and "
            "Implementation-class paths (ADR-0004)"
        ),
    )
    parser.add_argument(
        "--check-non-closing",
        nargs="?",
        const="",
        default=None,
        metavar="BASE",
        help=(
            "reject closing issue references (e.g. 'fixes#123') in commit "
            "messages between BASE and HEAD (default: ci/run.py's own "
            "comparison-base resolution, as for --diff-profile) and exit; "
            "prints 'non-closing: no closing references found' and exits 0, "
            "or prints one ::error:: line per violation and exits 1"
        ),
    )
    args = parser.parse_args(argv)
    _reject_combined_mode_flags(args, parser)

    if _exclusive_mode_count(args) > 1:
        parser.error(
            "--check-parity, --all-files, --files, "
            "--print-pre-commit-version, --print-fullsend-pre-commit-version, "
            "--diff-profile, and --check-non-closing cannot be combined "
            "with each other"
        )

    version_rc = _maybe_print_pinned_version(args)
    if version_rc is not None:
        return version_rc

    evaluator_rc = _maybe_run_diff_evaluator(args)
    if evaluator_rc is not None:
        return evaluator_rc

    online = args.online or (args.online_if_ci and _ci_is_enabled())
    if not online:
        os.environ.setdefault("ZIZMOR_NO_ONLINE_AUDITS", "true")

    if not CONFIG_PATH.exists():
        print(
            f"ERROR: the gate configuration {CONFIG_PATH} is missing; it is required.",
            file=sys.stderr,
        )
        return 1

    if args.check_parity:
        return _check_parity()

    scope_args = _scope_args(args)
    if scope_args is None:
        return 0
    return _run_each_config(
        _existing_config_paths(gate_only=args.gate_only), scope_args
    )


if __name__ == "__main__":
    sys.exit(main())
