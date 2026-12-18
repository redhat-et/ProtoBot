#!/usr/bin/env python3
"""Fail if a diff edits one side of the ProtoBotV2.md/Architecture.md mirror alone.

Used as the ``protobotv2-mirror-parity`` CI-only pre-commit hook
registered in ``.github/pre-commit-ci.yaml`` (a configuration
``scripts/lint.py`` executes, though ``lint.py`` never names this check
directly). Per ADR-0004
(``docs/decisions/0004-adopt-protobot-v2.md``), root ``Architecture.md``
carries an "Appendix: ProtoBot V2 Design" that mirrors
``docs/architecture/ProtoBotV2.md`` until pending Removal R6 (issue #394)
retires the standalone file. Issue #1247 found that a coding agent and
five review-agent iterations missed that a change to
``docs/architecture/ProtoBotV2.md`` also required a matching edit to the
``Architecture.md`` appendix (PR #1207); this check adds a mechanical
layer so a one-sided edit is caught in CI instead of requiring a
maintainer's manual review comment.

The check compares each file's content at a resolved comparison base
against the working tree (see ``scripts/git_base.py``): it does not
compare ``ProtoBotV2.md``'s content against ``Architecture.md``'s
appendix content directly, so pre-existing wording drift between the
two documents (title rewording, a section present in one but not
the other) is not itself flagged -- only an unbalanced *edit* is.
This also means a diff that touches neither file, or that edits both,
passes without inspecting whether the edits actually match each other;
that semantic judgment is a human and review-agent duty, not a
mechanical one (see the EARS and specification integrity note in
``AGENTS.md``).

Three ``docs/architecture/ProtoBotV2.md`` top-level (``##``) sections are
intentionally excluded from the mirror and from this check:
``What V2 drops from V1``, ``Relationship to V1``, and
``Related Documents``. Root ``Architecture.md``'s appendix "Contents of
this appendix" listing omits all three -- the first two compare V2
against the retired V1 design, which has no analog once V1 is gone, and
the third is ``ProtoBotV2.md``'s own related-documents list, distinct
from ``Architecture.md``'s separate top-level "Related Documents"
section. An edit confined to these sections requires no
``Architecture.md`` change and is not flagged.

When ``docs/architecture/ProtoBotV2.md`` no longer exists in the working
tree (Removal R6 has landed), the mirror obligation has ended and the
check passes without inspecting either file.

CommonMark fenced-code-block detection (``fenced_code_mask``) is shared
with ``scripts/check_adr_amendments.py`` and
``scripts/check_validator_spec_parity.py`` via ``scripts/markdown_fence.py``,
so a ``#`` comment inside a fenced example (e.g. a YAML requirement
record) is never mistaken for a live heading.

The comparison base is resolved with ``scripts/git_base.py``'s shared
``resolve_comparison_base``, matching ``scripts/check_baseline_ratchet.py``
and ``scripts/check_adr_amendments.py``: under ``CI=true`` only
``GITHUB_BASE_SHA`` and the event base ``GITHUB_EVENT_NAME`` selects are
consulted (no ``GITHUB_BASE_REF`` or default-branch probing, so a CI run
never resolves a base from a mutable branch tip); outside CI the ambient
environment additionally supplies ``PRE_COMMIT_FROM_REF``,
``GITHUB_BASE_REF``, and the default-branch candidates. When no base
resolves, CI fails closed naming the missing inputs; a local run exits 0
with a skip warning so offline development is not blocked. A base that
resolves to ``HEAD`` in CI also fails closed instead of silently comparing
the working tree with itself.

Single-PR repairability: class (b) — base-anchored, single-PR
repairable (see ``.agents/skills/single-pr-repairability/SKILL.md``).
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

try:
    import git_base
except ImportError:  # imported as ``scripts.<module>``
    from scripts import git_base

try:
    from markdown_fence import fenced_code_mask
except ImportError:  # imported as ``scripts.<module>``
    from scripts.markdown_fence import fenced_code_mask

try:
    from ci import ci_is_enabled as _ci_is_enabled
except ImportError:  # imported as ``scripts.<module>``
    from scripts.ci import ci_is_enabled as _ci_is_enabled

REPO_ROOT = Path(__file__).resolve().parent.parent
PROTOBOTV2_RELATIVE = Path("docs") / "architecture" / "ProtoBotV2.md"
ARCHITECTURE_RELATIVE = Path("Architecture.md")
APPENDIX_HEADING = "Appendix: ProtoBot V2 Design"

# See the module docstring's "intentionally excluded" paragraph: these
# three docs/architecture/ProtoBotV2.md top-level sections have no
# analog in Architecture.md's appendix and are never mirror-checked.
EXCLUDED_TOP_LEVEL_SECTIONS = frozenset(
    {
        "What V2 drops from V1",
        "Relationship to V1",
        "Related Documents",
    }
)

_HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*\S)[ \t]*$")

# Variables forwarded to git_base.resolve_comparison_base under CI,
# matching scripts/check_baseline_ratchet.py's CI_FORWARDED_ENV_VARS.
_CI_FORWARDED_ENV_VARS = (
    "GITHUB_EVENT_NAME",
    "GITHUB_BASE_SHA",
    *git_base.EVENT_BASE_ENV_VARS.values(),
)


def _unfenced_headings(text: str) -> list[tuple[int, str, int]]:
    """Return ``(level, title, line_index)`` for each unfenced ATX heading."""
    lines = text.splitlines()
    mask = fenced_code_mask(lines)
    headings: list[tuple[int, str, int]] = []
    for index, line in enumerate(lines):
        if mask[index]:
            continue
        match = _HEADING_RE.match(line)
        if match:
            headings.append((len(match.group(1)), match.group(2), index))
    return headings


def strip_excluded_sections(text: str) -> str:
    """Return *text* with ``EXCLUDED_TOP_LEVEL_SECTIONS``' ``##`` sections removed.

    A removed section runs from its own ``##`` heading line up to (but not
    including) the next ``##`` heading, or the end of the document.
    """
    if not text:
        return text
    lines = text.splitlines(keepends=True)
    top_level = [
        (title, index) for level, title, index in _unfenced_headings(text) if level == 2
    ]
    drop_ranges: list[tuple[int, int]] = []
    for position, (title, start) in enumerate(top_level):
        if title not in EXCLUDED_TOP_LEVEL_SECTIONS:
            continue
        end = (
            top_level[position + 1][1] if position + 1 < len(top_level) else len(lines)
        )
        drop_ranges.append((start, end))
    if not drop_ranges:
        return text
    kept = [
        line
        for index, line in enumerate(lines)
        if not any(start <= index < end for start, end in drop_ranges)
    ]
    return "".join(kept)


def extract_appendix_section(text: str) -> str:
    """Return the "Appendix: ProtoBot V2 Design" section body, or ``""``.

    The section runs from just after its own heading up to the next
    heading at the same level or shallower, or the end of the document.
    """
    if not text:
        return ""
    headings = _unfenced_headings(text)
    lines = text.splitlines(keepends=True)
    for position, (level, title, index) in enumerate(headings):
        if title != APPENDIX_HEADING:
            continue
        end = len(lines)
        for next_level, _next_title, next_index in headings[position + 1 :]:
            if next_level <= level:
                end = next_index
                break
        return "".join(lines[index + 1 : end])
    return ""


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

    *ref* must already have been validated with ``git_base.git_ref_exists``.
    """
    result = _git(repo_root, "show", f"{ref}:{path}")
    if result.returncode != 0:
        return None
    return result.stdout


def _read_working_tree_file(repo_root: Path, relative: Path) -> str | None:
    """Return the working-tree contents of *relative*, or ``None`` if absent."""
    path = repo_root / relative
    try:
        if not path.is_file():
            return None
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _resolve_base(repo_root: Path, explicit_ref: str | None) -> tuple[str | None, bool]:
    """Return ``(base, is_head)`` for the comparison base.

    Mirrors ``scripts/check_baseline_ratchet.py``'s auto-detection:
    CI consults only ``GITHUB_BASE_SHA`` and the event base field;
    outside CI the ambient environment supplies the remaining tiers.
    """
    if explicit_ref is not None:
        return git_base.resolve_comparison_base(repo_root, explicit_ref=explicit_ref)
    if _ci_is_enabled():
        env = {name: os.environ.get(name, "") for name in _CI_FORWARDED_ENV_VARS}
        return git_base.resolve_comparison_base(
            repo_root, env=env, default_candidates=()
        )
    return git_base.resolve_comparison_base(repo_root)


def _resolve_base_or_message(
    repo_root: Path, base_ref: str | None
) -> tuple[str | None, list[str] | None]:
    """Return ``(base, None)`` on success, or ``(None, messages)`` to return early.

    *messages* is ``None`` when a usable base was resolved (including a
    resolved-but-rejected self-comparison, which raises instead of
    returning here). Callers treat a non-``None`` *messages* as the
    final ``check_repo`` result paired with its matching exit code,
    which this helper does not compute -- see its two call sites.
    """
    base, is_head = _resolve_base(repo_root, base_ref)
    if base is None:
        if _ci_is_enabled():
            return None, [
                git_base.build_ci_missing_base_message(
                    repo_root, os.environ, "ERROR: mirror parity check failed: "
                )
            ]
        warning = (
            "WARNING: protobotv2-mirror-parity skipped: could not resolve a "
            "comparison base"
        )
        return None, [warning]
    if _ci_is_enabled():
        try:
            git_base.reject_self_comparison(
                repo_root,
                base,
                is_head=is_head,
                is_ci=True,
                label="the comparison base",
            )
        except git_base.SelfComparisonError as error:
            return None, [f"ERROR: mirror parity check failed: {error}"]
    return base, None


def _mirror_diagnostic(pv2_changed: bool, appendix_changed: bool) -> str | None:
    """Return the one-sided-edit diagnostic for *pv2_changed*/*appendix_changed*.

    Returns ``None`` when both or neither side changed.
    """
    if pv2_changed and not appendix_changed:
        return (
            f"ERROR: {PROTOBOTV2_RELATIVE.as_posix()} changed without a "
            f"matching edit to {ARCHITECTURE_RELATIVE.as_posix()}'s "
            f'"{APPENDIX_HEADING}" (ADR-0004 mirror; the appendix persists '
            "until Removal R6 retires the standalone file)."
        )
    if appendix_changed and not pv2_changed:
        return (
            f'ERROR: {ARCHITECTURE_RELATIVE.as_posix()}\'s "{APPENDIX_HEADING}" '
            f"changed without a matching edit to "
            f"{PROTOBOTV2_RELATIVE.as_posix()} (ADR-0004 mirror)."
        )
    return None


def check_repo(
    repo_root: Path = REPO_ROOT, base_ref: str | None = None
) -> tuple[int, list[str]]:
    """Compare the working tree against the resolved base for mirror parity.

    Returns ``(exit_code, messages)``. Exit 0 with a skip warning when no
    base can be resolved outside CI. In CI, exit 1 if no base resolves or
    the resolved base equals ``HEAD``. Exit 0 when
    ``docs/architecture/ProtoBotV2.md`` no longer exists in the working
    tree (Removal R6 has landed), or when an edit to one side of the
    mirror is matched by an edit to the other. Exit 1 when one side
    changed without the other.
    """
    new_pv2 = _read_working_tree_file(repo_root, PROTOBOTV2_RELATIVE)
    if new_pv2 is None:
        removed_message = (
            f"{PROTOBOTV2_RELATIVE.as_posix()} no longer exists (Removal R6); "
            "mirror-parity check does not apply."
        )
        return 0, [removed_message]

    base, early_messages = _resolve_base_or_message(repo_root, base_ref)
    if base is None:
        assert early_messages is not None
        exit_code = 1 if early_messages[0].startswith("ERROR") else 0
        return exit_code, early_messages

    old_pv2 = git_show_file(repo_root, base, PROTOBOTV2_RELATIVE.as_posix())
    new_arch = _read_working_tree_file(repo_root, ARCHITECTURE_RELATIVE)
    old_arch = git_show_file(repo_root, base, ARCHITECTURE_RELATIVE.as_posix())

    pv2_changed = strip_excluded_sections(old_pv2 or "") != strip_excluded_sections(
        new_pv2
    )
    appendix_changed = extract_appendix_section(
        old_arch or ""
    ) != extract_appendix_section(new_arch or "")

    diagnostic = _mirror_diagnostic(pv2_changed, appendix_changed)
    if diagnostic is not None:
        return 1, [diagnostic]
    return 0, ["protobotv2-mirror-parity: no one-sided mirror edit found."]


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and run the mirror-parity check."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help="positional file arguments are accepted and ignored for CLI "
        "compatibility with sibling check scripts",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="repository root (default: parent of scripts/)",
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help="explicit comparison base ref (default: auto-detected)",
    )
    args = parser.parse_args(argv)
    exit_code, messages = check_repo(repo_root=args.repo_root, base_ref=args.base_ref)
    stream = sys.stderr if exit_code else sys.stdout
    for message in messages:
        print(message, file=stream)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
