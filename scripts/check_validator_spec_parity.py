#!/usr/bin/env python3
"""Fail if validator diagnostic codes are missing from documentation.

Used as the ``validator-spec-parity`` local pre-commit hook (and via
``scripts/lint.py``). Every exported ``Code*`` diagnostic constant under
``validator/internal/`` must appear in ``validator/README.md`` and be
listed in ``docs/architecture/ProtoBotV2.md`` and in the registered
specification artifact ``Architecture.md``. Checkouts that have not moved the
document to the repository root yet are still supported: the architecture
spec path resolves to the first of ``Architecture.md`` or the legacy
``docs/architecture.md`` that exists (``Architecture.md`` wins when both
do). Raw string literals in
``validator/internal/specvalidation/`` that duplicate an exported
``Code*`` value are also rejected.

``extract_validator_section`` ignores ``_VALIDATOR_HEADING`` and
``_ANY_HEADING`` matches that fall inside a fenced code block, using
the shared ``scripts/markdown_fence.py`` helper (also used by
``scripts/check_adr_amendments.py``) so a ``#`` comment or an example
heading quoted inside a fence cannot truncate or prematurely open the
Validator section (see issue #648).
"""

from __future__ import annotations

import argparse
import bisect
import re
import sys
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
VALIDATOR_INTERNAL = Path("validator") / "internal"
README_RELATIVE = Path("validator") / "README.md"
SPEC_RELATIVE = Path("docs") / "architecture" / "ProtoBotV2.md"
ARCH_SPEC_RELATIVE = Path("Architecture.md")
LEGACY_ARCH_SPEC_RELATIVE = Path("docs") / "architecture.md"
SPECVALIDATION_DIR = VALIDATOR_INTERNAL / "specvalidation"


def _arch_spec_relative(root: Path) -> Path:
    """Return the architecture spec path relative to *root*.

    Prefers the repository-root ``Architecture.md`` and falls back to the
    legacy ``docs/architecture.md`` so checkouts on both sides of the move
    pass. When neither exists, returns the canonical ``Architecture.md``
    so the read error names the current path.
    """
    if (root / ARCH_SPEC_RELATIVE).exists():
        return ARCH_SPEC_RELATIVE
    if (root / LEGACY_ARCH_SPEC_RELATIVE).exists():
        return LEGACY_ARCH_SPEC_RELATIVE
    return ARCH_SPEC_RELATIVE


_CODE_VALUE = r"[a-z0-9]+(?:_[a-z0-9]+)*\.[a-z0-9]+(?:_[a-z0-9]+)*"
_CONST_ASSIGN = re.compile(
    r"^\s*(?:const\s+)?(?P<name>Code[A-Za-z0-9_]*)(?:\s+[A-Za-z0-9_.]+)?\s*=\s*"
    r"(?P<quote>[\"`])(?P<value>" + _CODE_VALUE + r")(?P=quote)"
)
_POTENTIAL_CODE_ASSIGN = re.compile(
    r"^\s*(?:const\s+)?(?P<name>Code[A-Za-z0-9_]*)(?:\s+[A-Za-z0-9_.]+)?\s*="
)
_LINE_COMMENT = re.compile(r"^\s*//")
_STRING_LIT = re.compile(r"`[^`]*`|\"(?:[^\"\\]|\\.)*\"")
_BACKTICK_CODE = re.compile(r"`(" + _CODE_VALUE + r")`")
_VALIDATOR_HEADING = re.compile(r"(?m)^(?P<hashes>#{2,6})[ \t]+Validator[ \t]*$")
_ANY_HEADING = re.compile(r"(?m)^(?P<hashes>#{1,6})[ \t]+")


class ValidatorSpecParityError(ValueError):
    """A diagnostic-code documentation input cannot be read or parsed."""


@dataclass(frozen=True)
class CodeConstant:
    """One exported ``Code*`` diagnostic constant."""

    name: str
    value: str
    rel_path: str
    line: int


@dataclass(frozen=True)
class RawStringDuplicate:
    """A raw diagnostic string that duplicates an exported constant."""

    rel_path: str
    line: int
    value: str
    constant_name: str


@dataclass(frozen=True)
class ParityReport:
    """Parity result for one repository tree."""

    constants: tuple[CodeConstant, ...]
    missing_in_readme: tuple[str, ...]
    missing_in_protobot_v2: tuple[str, ...]
    missing_in_architecture_md: tuple[str, ...]
    raw_string_duplicates: tuple[RawStringDuplicate, ...]
    errors: tuple[str, ...]
    architecture_md: str = "Architecture.md"

    @property
    def ok(self) -> bool:
        """Return True when every constant is documented and no errors exist."""
        return not (
            self.missing_in_readme
            or self.missing_in_protobot_v2
            or self.missing_in_architecture_md
            or self.raw_string_duplicates
            or self.errors
        )


def humanize_code(code: str) -> str:
    """Return a prose form of *code* by replacing dots and underscores."""
    return code.replace(".", " ").replace("_", " ")


def strip_block_comments(text: str) -> str:
    """Replace ``/* ... */`` comments with spaces, preserving newlines."""
    pieces: list[str] = []
    index = 0
    length = len(text)
    while index < length:
        start = text.find("/*", index)
        if start < 0:
            pieces.append(text[index:])
            break
        pieces.append(text[index:start])
        end = text.find("*/", start + 2)
        if end < 0:
            comment = text[start:]
            pieces.append(re.sub(r"[^\n]", " ", comment))
            break
        comment = text[start : end + 2]
        pieces.append(re.sub(r"[^\n]", " ", comment))
        index = end + 2
    return "".join(pieces)


def parse_code_constants(text: str, rel_path: str) -> list[CodeConstant]:
    """Return exported diagnostic constants declared in Go source *text*."""
    source = strip_block_comments(text)
    constants: list[CodeConstant] = []
    for line_number, raw_line in enumerate(source.splitlines(), start=1):
        if _LINE_COMMENT.match(raw_line):
            continue
        code_part, _, _trailing = raw_line.partition("//")
        match = _CONST_ASSIGN.match(code_part)
        if match is None:
            continue
        constants.append(
            CodeConstant(
                name=match.group("name"),
                value=match.group("value"),
                rel_path=rel_path,
                line=line_number,
            )
        )
    return constants


def find_unmatched_code_constants(text: str, rel_path: str) -> list[str]:
    """Return errors for lines with Code* assignments that do not match _CONST_ASSIGN."""
    source = strip_block_comments(text)
    errors: list[str] = []
    for line_number, raw_line in enumerate(source.splitlines(), start=1):
        if _LINE_COMMENT.match(raw_line):
            continue
        code_part, _, _trailing = raw_line.partition("//")
        if _POTENTIAL_CODE_ASSIGN.match(code_part) and not _CONST_ASSIGN.match(
            code_part
        ):
            errors.append(
                f"{rel_path}:{line_number}: unmatched diagnostic code "
                f"constant declaration: {code_part.strip()}"
            )
    return errors


def extract_documented_codes(text: str) -> set[str]:
    """Return diagnostic-code strings quoted in Markdown backticks."""
    return set(_BACKTICK_CODE.findall(text))


def _unfenced_matches(
    text: str, pattern: re.Pattern[str], start: int = 0
) -> Iterator[re.Match[str]]:
    """Yield *pattern* matches in *text* at or after *start* outside fences.

    A match whose line falls inside a CommonMark fenced code block (per
    ``scripts.markdown_fence.fenced_code_mask``) is skipped, so a ``#``
    comment or an example heading quoted only inside a fence is never
    mistaken for a live Markdown heading.
    """
    try:
        from markdown_fence import fenced_code_mask
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.markdown_fence import fenced_code_mask

    lines = text.splitlines()
    fenced = fenced_code_mask(lines)
    offsets: list[int] = []
    pos = 0
    for line in text.splitlines(keepends=True):
        offsets.append(pos)
        pos += len(line)
    for match in pattern.finditer(text, start):
        line_index = bisect.bisect_right(offsets, match.start()) - 1
        if 0 <= line_index < len(fenced) and fenced[line_index]:
            continue
        yield match


def extract_validator_section(text: str) -> str:
    """Return the Validator component section, or an empty string."""
    match = next(_unfenced_matches(text, _VALIDATOR_HEADING), None)
    if match is None:
        return ""
    start = match.end()
    level = len(match.group("hashes"))
    for nxt in _unfenced_matches(text, _ANY_HEADING, start):
        if len(nxt.group("hashes")) <= level:
            return text[start : nxt.start()]
    return text[start:]


def spec_listing_text(text: str, *, require_section: bool = False) -> str:
    """Return Validator-section text.

    Fall back to the whole document unless *require_section* is set. With
    *require_section*, a missing or blank section yields an empty string, so a
    renamed heading cannot widen the search to the whole document.
    """
    section = extract_validator_section(text)
    if section.strip() or require_section:
        return section
    return text


def is_listed_in_spec(code: str, spec_text: str) -> bool:
    """Return True when *code* appears as an exact token in *spec_text*."""
    if not code or not spec_text.strip():
        return False
    pattern = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(code)}(?![A-Za-z0-9_])")
    return bool(pattern.search(spec_text))


def find_raw_string_duplicates(
    text: str,
    rel_path: str,
    constants_by_value: dict[str, str],
) -> list[RawStringDuplicate]:
    """Return raw diagnostic strings that duplicate exported constants."""
    source = strip_block_comments(text)
    lines_without_comments: list[str] = []
    for line in source.splitlines(keepends=True):
        code_part, _, _ = line.partition("//")
        if not code_part.endswith("\n") and line.endswith("\n"):
            code_part += "\n"
        lines_without_comments.append(code_part)
    cleaned_source = "".join(lines_without_comments)

    duplicates: list[RawStringDuplicate] = []
    lines = cleaned_source.splitlines()
    for match in _STRING_LIT.finditer(cleaned_source):
        lit = match.group(0)[1:-1]
        constant_name = constants_by_value.get(lit)
        if constant_name is None:
            continue
        line_number = cleaned_source[: match.start()].count("\n") + 1
        line = lines[line_number - 1] if line_number <= len(lines) else ""
        if _CONST_ASSIGN.match(line):
            continue
        duplicates.append(
            RawStringDuplicate(
                rel_path=rel_path,
                line=line_number,
                value=lit,
                constant_name=constant_name,
            )
        )
    return duplicates


def _relative_posix(path: Path, repo_root: Path) -> str:
    """Return *path* as a posix path relative to *repo_root* when possible."""
    try:
        return path.resolve().relative_to(repo_root.resolve()).as_posix()
    except (ValueError, OSError):
        return path.as_posix()


def _read_text(path: Path) -> str:
    """Return UTF-8 text from *path*, or raise ValidatorSpecParityError."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise ValidatorSpecParityError(
            f"{path.as_posix()}: cannot read file ({type(error).__name__})"
        ) from None


def _iter_go_sources(internal_root: Path) -> list[Path]:
    """Return non-test Go files under *internal_root*."""
    sources: list[Path] = []
    for path in sorted(internal_root.rglob("*.go")):
        try:
            is_file = path.is_file()
        except OSError:
            continue
        if not is_file:
            continue
        try:
            rel = path.relative_to(internal_root)
        except ValueError:
            continue
        if rel.name.endswith("_test.go"):
            continue
        if "testdata" in rel.parts:
            continue
        sources.append(path)
    return sources


def collect_constants(repo_root: Path) -> tuple[list[CodeConstant], list[str]]:
    """Parse diagnostic constants from ``validator/internal/``."""
    errors: list[str] = []
    internal = repo_root / VALIDATOR_INTERNAL
    try:
        is_dir = internal.is_dir()
    except OSError as error:
        return [], [f"{VALIDATOR_INTERNAL.as_posix()}: {type(error).__name__}"]
    if not is_dir:
        return [], [f"{VALIDATOR_INTERNAL.as_posix()} is missing or not a directory"]
    constants: list[CodeConstant] = []
    for path in _iter_go_sources(internal):
        rel_path = _relative_posix(path, repo_root)
        try:
            text = _read_text(path)
        except ValidatorSpecParityError as error:
            errors.append(str(error))
            continue
        constants.extend(parse_code_constants(text, rel_path))
        errors.extend(find_unmatched_code_constants(text, rel_path))
    constants.sort(key=lambda item: (item.value, item.rel_path, item.line))
    return constants, errors


def collect_raw_string_duplicates(
    repo_root: Path,
    constants: Iterable[CodeConstant],
) -> tuple[list[RawStringDuplicate], list[str]]:
    """Find raw diagnostic strings in ``specvalidation`` that duplicate constants."""
    constants_by_value = {item.value: item.name for item in constants}
    if not constants_by_value:
        return [], []
    errors: list[str] = []
    duplicates: list[RawStringDuplicate] = []
    specvalidation = repo_root / SPECVALIDATION_DIR
    try:
        is_dir = specvalidation.is_dir()
    except OSError as error:
        return [], [f"{SPECVALIDATION_DIR.as_posix()}: {type(error).__name__}"]
    if not is_dir:
        return [], []
    for path in _iter_go_sources(specvalidation):
        rel_path = _relative_posix(path, repo_root)
        try:
            text = _read_text(path)
        except ValidatorSpecParityError as error:
            errors.append(str(error))
            continue
        duplicates.extend(
            find_raw_string_duplicates(text, rel_path, constants_by_value)
        )
    duplicates.sort(key=lambda item: (item.rel_path, item.line, item.value))
    return duplicates, errors


def evaluate(repo_root: Path) -> ParityReport:
    """Compare declared diagnostic constants against README and spec documents."""
    constants, errors = collect_constants(repo_root)
    if not constants:
        errors.append(
            f"no diagnostic constants found under {VALIDATOR_INTERNAL.as_posix()}"
        )
    duplicates, duplicate_errors = collect_raw_string_duplicates(repo_root, constants)
    errors.extend(duplicate_errors)

    readme_text = ""
    readme_path = repo_root / README_RELATIVE
    try:
        readme_text = _read_text(readme_path)
    except ValidatorSpecParityError as error:
        errors.append(str(error))

    listing = ""
    spec_path = repo_root / SPEC_RELATIVE
    try:
        spec_text = _read_text(spec_path)
    except ValidatorSpecParityError as error:
        errors.append(str(error))
    else:
        listing = spec_listing_text(spec_text, require_section=True)
        if not listing.strip():
            errors.append(
                f"{SPEC_RELATIVE.as_posix()} has no non-empty "
                "'Validator' section (heading levels 2-6)"
            )
    # An unreadable file or a missing section is already reported above;
    # listing every constant as absent would only bury that error.
    spec_checkable = bool(listing.strip())

    arch_relative = _arch_spec_relative(repo_root)
    arch_listing = ""
    arch_path = repo_root / arch_relative
    try:
        arch_text = _read_text(arch_path)
    except ValidatorSpecParityError as error:
        errors.append(str(error))
    else:
        arch_listing = spec_listing_text(arch_text, require_section=True)
        if not arch_listing.strip():
            errors.append(
                f"{arch_relative.as_posix()} has no non-empty "
                "'Validator' section (heading levels 2-6)"
            )
    # An unreadable file or a missing section is already reported above;
    # listing every constant as absent would only bury that error.
    arch_checkable = bool(arch_listing.strip())

    documented = extract_documented_codes(readme_text)
    missing_readme: list[str] = []
    missing_spec: list[str] = []
    missing_arch: list[str] = []
    seen: set[str] = set()
    for constant in constants:
        if constant.value in seen:
            continue
        seen.add(constant.value)
        if constant.value not in documented:
            missing_readme.append(constant.value)
        if spec_checkable and not is_listed_in_spec(constant.value, listing):
            missing_spec.append(constant.value)
        if arch_checkable and not is_listed_in_spec(constant.value, arch_listing):
            missing_arch.append(constant.value)
    return ParityReport(
        constants=tuple(constants),
        missing_in_readme=tuple(missing_readme),
        missing_in_protobot_v2=tuple(missing_spec),
        missing_in_architecture_md=tuple(missing_arch),
        raw_string_duplicates=tuple(duplicates),
        errors=tuple(errors),
        architecture_md=arch_relative.as_posix(),
    )


# Appended once, not per-code, after the missing_in_architecture_md
# block: the split-gate constraint is the same regardless of how many
# codes are missing, and repeating it per code would just add noise.
_SPLIT_GATE_GUIDANCE = (
    "Note: {architecture_md} is Specification-class and validator/ is "
    "Implementation-class. The split gate forbids modifying both in the "
    "same PR. Document new diagnostic codes in {architecture_md} via a "
    "precursor Specification-class PR before landing the Go implementation."
)


def _format_missing_codes(
    codes: tuple[str, ...],
    verb: str,
    destination: str,
    locations: dict[str, list[str]],
) -> list[str]:
    """Return one ``ERROR: diagnostic code ...`` line per missing *codes* entry.

    *verb* is ``"documented"`` or ``"listed"``, matching each destination's
    established phrasing (``validator/README.md`` is "documented in";
    ``ProtoBotV2.md`` and ``Architecture.md`` are "listed in").
    """
    lines: list[str] = []
    for code in codes:
        where = ", ".join(locations.get(code, []))
        suffix = f" ({where})" if where else ""
        lines.append(
            f"ERROR: diagnostic code {code}{suffix} is not {verb} in {destination}"
        )
    return lines


def format_report(report: ParityReport) -> list[str]:
    """Return stderr diagnostic lines for a failing *report*."""
    lines: list[str] = []
    for error in report.errors:
        lines.append(f"ERROR: {error}")
    locations: dict[str, list[str]] = {}
    for constant in report.constants:
        locations.setdefault(constant.value, []).append(
            f"{constant.name} at {constant.rel_path}:{constant.line}"
        )
    lines.extend(
        _format_missing_codes(
            report.missing_in_readme,
            "documented",
            README_RELATIVE.as_posix(),
            locations,
        )
    )
    lines.extend(
        _format_missing_codes(
            report.missing_in_protobot_v2, "listed", SPEC_RELATIVE.as_posix(), locations
        )
    )
    lines.extend(
        _format_missing_codes(
            report.missing_in_architecture_md,
            "listed",
            report.architecture_md,
            locations,
        )
    )
    if report.missing_in_architecture_md:
        lines.append(
            _SPLIT_GATE_GUIDANCE.format(architecture_md=report.architecture_md)
        )
    for duplicate in report.raw_string_duplicates:
        lines.append(
            "ERROR: raw diagnostic string "
            f"{duplicate.value} in {duplicate.rel_path}:{duplicate.line} "
            f"duplicates exported constant {duplicate.constant_name}"
        )
    return lines


def check(repo_root: Path = REPO_ROOT) -> int:
    """Return 0 when diagnostic constants match README and spec documents."""
    report = evaluate(repo_root)
    if report.ok:
        print(
            f"Validated {len(report.constants)} diagnostic code(s) against "
            f"{README_RELATIVE.as_posix()}, {SPEC_RELATIVE.as_posix()}, and "
            f"{_arch_spec_relative(repo_root).as_posix()}."
        )
        return 0
    for line in format_report(report):
        print(line, file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and check diagnostic-code documentation parity."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "files",
        nargs="*",
        help="positional file arguments are accepted and ignored for CLI compatibility with sibling check scripts",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="repository root (default: parent of scripts/)",
    )
    args = parser.parse_args(argv)
    return check(repo_root=args.repo_root)


if __name__ == "__main__":
    sys.exit(main())
