#!/usr/bin/env python3
"""Check that the offline Markdown checks agree with markdownlint-cli2.

The offline gate emulates markdownlint's ``MD013/line-length`` and
``MD018/no-missing-space-atx`` rules in Python
(``scripts/check_markdown_line_length.py`` and
``scripts/check_markdown_atx_headings.py``). This script proves
behavioral parity on a fixture corpus under
``tests/fixtures/markdownlint_parity/``. Each fixture file holds the
edge cases for one rule. A companion JSON file records the line numbers
that markdownlint-cli2 flags. The corpus is the shared test oracle: a
change to either checker that breaks parity fails here.

Two comparison sources exist:

- The recorded expectations (``<rule>.json``). This needs only the
  Python standard library, so the test runs anywhere, including the
  offline gate's sandbox.
- A live markdownlint-cli2 run (the oracle). The run needs Node.js and
  npm access to install ``markdownlint-cli2@0.24.2``, the version frozen
  in ``.github/pre-commit-ci.yaml``. The live oracle is authoritative:
  the recorded expectations are a cache of its decisions, checked against
  it whenever the binary is available.

Usage::

    python3 scripts/test_markdown_gate_parity.py
    python3 scripts/test_markdown_gate_parity.py --online-if-ci
    python3 scripts/test_markdown_gate_parity.py --record

Default mode compares the Python checkers against the recorded
expectations. When ``markdownlint-cli2`` resolves on ``PATH`` (or through
the ``MARKDOWNLINT_CLI2`` environment variable), the recorded
expectations and the Python checkers are also compared against a live
oracle run. With ``--online-if-ci``, a missing oracle is a hard failure
when ``CI=true``; without it, the oracle check is skipped with a note.
With ``--record``, the recorded expectations are regenerated from the
live oracle; this requires the oracle.

The ``MARKDOWNLINT_CLI2`` environment variable names the executable to
use instead of the ``markdownlint-cli2`` found on ``PATH``.

Exit codes: 0 when every comparison agrees, 1 otherwise.

Known differences from markdownlint that this corpus deliberately does
not cover (documented in the checker docstrings): ``strict: true``
handling, multi-line link reference definitions, container-block lazy
continuation (for example, a list followed by a blank line and an
indented line), ATX headings of seven or more ``#`` characters
(markdownlint's regex is unanchored in width), leading-space ATX heading
lines (markdownlint's MD018 anchors at column 0), and lines ending with
a ``#`` run (markdownlint exempts them). The Python checkers test these
shapes in their own unit tests; only shapes where the two agree belong
in the shared corpus. HTML and math blocks below an over-length line are
covered because both sides agree on them (neither masks those blocks).

Adding a corpus entry: add the construct to the fixture file, regenerate
the JSON recordings with ``--record``, and keep the Python checkers and
the oracle in agreement. If a construct exposes a parity defect, fix the
relevant checker in the same change; do not record an expectation that
only the oracle (or only the checker) satisfies. Issue #856 added
``scripts/check_markdown_emphasis_style.py`` for MD049, registered in
``_CASES`` below with its own fixture and recordings.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

if __package__:
    from scripts import check_markdown_atx_headings as _atx_checker
    from scripts import check_markdown_emphasis_style as _emphasis_checker
    from scripts import check_markdown_line_length as _line_checker
    from scripts import check_markdown_ol_prefix as _ol_prefix_checker
else:
    import check_markdown_atx_headings as _atx_checker
    import check_markdown_emphasis_style as _emphasis_checker
    import check_markdown_line_length as _line_checker
    import check_markdown_ol_prefix as _ol_prefix_checker

REPO_ROOT = Path(__file__).resolve().parent.parent
FIXTURE_DIR = REPO_ROOT / "tests" / "fixtures" / "markdownlint_parity"
CONFIG_PATH = REPO_ROOT / ".github" / "markdownlint-cli2.yaml"

# (rule id, fixture stem, checker module). The checker modules expose
# find_violations(text) -> list[tuple[int, str]].
_CASES = [
    ("MD013", "md013", _line_checker),
    ("MD018", "md018", _atx_checker),
    ("MD049", "md049", _emphasis_checker),
    ("MD029", "md029", _ol_prefix_checker),
]

# A markdownlint-cli2 default-reporter line, for example:
# fixture.md:24:81 error MD013/line-length Line length [Expected: 80; ...]
_ORACLE_LINE = re.compile(
    r"^(?P<path>[^\s:][^:\n]*):(?P<line>\d+):\d+\s+(?:error|warning)\s+(?P<rule>MD\d+)\b"
)


def _ci_is_enabled() -> bool:
    """Return whether the environment sets ``CI=true``.

    Deferred import, mirroring ``scripts/lint.py``: the module name is
    resolvable both as ``ci`` (entry script in ``scripts/``) and as
    ``scripts.ci`` (namespace package import from the repository root).
    """
    try:
        from ci import ci_is_enabled
    except ImportError:  # imported as ``scripts.<module>``
        from scripts.ci import ci_is_enabled

    return ci_is_enabled()


def _python_flagged_lines(checker, text: str) -> list[int]:
    """Return the sorted line numbers *checker* reports for *text*."""
    return sorted(line_number for line_number, _line in checker.find_violations(text))


def _oracle_command() -> list[str] | None:
    """Return the markdownlint-cli2 command, or ``None`` when absent."""
    override = os.environ.get("MARKDOWNLINT_CLI2")
    if override:
        return [override]
    found = shutil.which("markdownlint-cli2")
    return [found] if found else None


def _oracle_flagged_lines(command: list[str], fixture: Path, rule: str) -> list[int]:
    """Return the line numbers the oracle reports *rule* for *fixture*."""
    completed = subprocess.run(
        [*command, "--config", str(CONFIG_PATH), str(fixture)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    output = completed.stdout + completed.stderr
    lines: list[int] = []
    for raw in output.splitlines():
        match = _ORACLE_LINE.match(raw)
        if match and match.group("rule") == rule:
            lines.append(int(match.group("line")))
    return sorted(set(lines))


def _read_recordings(fixture_stem: str, rule: str) -> list[int]:
    """Return the recorded flagged lines; raise ``ValueError`` if bad."""
    recordings_path = FIXTURE_DIR / f"{fixture_stem}.json"
    try:
        document = json.loads(recordings_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(
            f"{recordings_path.name}: recorded expectations missing; "
            "regenerate with --record"
        ) from None
    except json.JSONDecodeError as error:
        raise ValueError(f"{recordings_path.name}: invalid JSON: {error}") from None
    if not isinstance(document, dict) or document.get("rule") != rule:
        raise ValueError(f"{recordings_path.name}: missing or wrong 'rule' entry")
    flagged = document.get("flagged_lines")
    if (
        not isinstance(flagged, list)
        or any(not isinstance(item, int) or isinstance(item, bool) for item in flagged)
        or flagged != sorted(set(flagged))
        or any(item < 1 for item in flagged)
    ):
        raise ValueError(
            f"{recordings_path.name}: 'flagged_lines' must be a sorted list of "
            "unique 1-based line numbers"
        )
    return list(flagged)


def _write_recordings(fixture_stem: str, rule: str, flagged: list[int]) -> None:
    recordings_path = FIXTURE_DIR / f"{fixture_stem}.json"
    document = {
        "rule": rule,
        "fixture": f"{fixture_stem}.md",
        "oracle": "markdownlint-cli2 v0.24.2 (markdownlint v0.42.2)",
        "flagged_lines": flagged,
    }
    recordings_path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def _format_lines(lines: list[int]) -> str:
    return ", ".join(str(line) for line in lines) or "(none)"


def _compare(
    failures: list[str],
    label: str,
    rule: str,
    fixture_stem: str,
    actual: list[int],
    expected: list[int],
) -> None:
    if actual != expected:
        failures.append(
            f"{label}: {rule} {fixture_stem}.md: flagged lines differ\n"
            f"  expected: {_format_lines(expected)}\n"
            f"  actual:   {_format_lines(actual)}"
        )


def run(online_if_ci: bool, record: bool) -> int:
    """Run every parity comparison; return 0 on success, 1 otherwise."""
    command = _oracle_command()
    if online_if_ci and _ci_is_enabled() and command is None:
        print(
            "MARKDOWNLINT-CLI2 NOT FOUND: --online-if-ci was set and CI=true, "
            "but markdownlint-cli2 is not on PATH and MARKDOWNLINT_CLI2 is "
            "unset.",
            file=sys.stderr,
        )
        return 1

    if record:
        if command is None:
            print(
                "MARKDOWNLINT-CLI2 NOT FOUND: --record requires the oracle.",
                file=sys.stderr,
            )
            return 1
        for rule, fixture_stem, _checker in _CASES:
            fixture = FIXTURE_DIR / f"{fixture_stem}.md"
            flagged = _oracle_flagged_lines(command, fixture, rule)
            _write_recordings(fixture_stem, rule, flagged)
            print(f"{rule} {fixture_stem}.json: recorded {_format_lines(flagged)}")
        return 0

    failures: list[str] = []
    for rule, fixture_stem, checker in _CASES:
        fixture = FIXTURE_DIR / f"{fixture_stem}.md"
        try:
            text = fixture.read_text(encoding="utf-8")
        except OSError as error:
            failures.append(f"{fixture_stem}.md: cannot read fixture: {error}")
            continue
        python_lines = _python_flagged_lines(checker, text)
        try:
            recorded_lines = _read_recordings(fixture_stem, rule)
        except ValueError as error:
            failures.append(str(error))
            continue
        _compare(
            failures,
            "PYTHON vs RECORDED",
            rule,
            fixture_stem,
            python_lines,
            recorded_lines,
        )
        if command is not None:
            oracle_lines = _oracle_flagged_lines(command, fixture, rule)
            _compare(
                failures,
                "PYTHON vs ORACLE",
                rule,
                fixture_stem,
                python_lines,
                oracle_lines,
            )
            _compare(
                failures,
                "ORACLE vs RECORDED (regenerate with --record)",
                rule,
                fixture_stem,
                oracle_lines,
                recorded_lines,
            )
        else:
            print(
                f"NOTE: markdownlint-cli2 not found; {rule} checked "
                "against recorded expectations only."
            )

    if failures:
        for failure in failures:
            print(f"PARITY FAILURE: {failure}", file=sys.stderr)
        return 1
    print(f"markdown gate parity OK ({len(_CASES)} rules).")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and run the parity comparison."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--online-if-ci",
        action="store_true",
        help=(
            "require the markdownlint-cli2 oracle when CI=true; "
            "without it, use the recorded expectations and a skip note"
        ),
    )
    parser.add_argument(
        "--record",
        action="store_true",
        help="regenerate the JSON recordings from the live oracle",
    )
    args = parser.parse_args(argv)
    return run(online_if_ci=args.online_if_ci, record=args.record)


if __name__ == "__main__":
    sys.exit(main())
