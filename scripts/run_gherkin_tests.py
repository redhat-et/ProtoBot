#!/usr/bin/env python3
"""Run the Gherkin feature-file suite and print the association report.

Thin wrapper around ``tests/gherkin``'s two Go commands (see
``tests/gherkin/README.md`` for the tagging conventions and the commands
run directly): builds and runs ``cmd/run-features`` against
``tests/gherkin/features`` (or ``--features``), recording a Cucumber JSON
execution report in a temporary file, then runs ``cmd/extract-req-tags``
against that report and writes its deterministic requirement-association
JSON to stdout (or ``--out``).

The test runner's own progress output goes to stderr, so stdout carries
only the association report JSON (or nothing, when ``--out`` is given)
and is safe to pipe into a JSON consumer.

Exits with the test runner's exit code (non-zero when any scenario
failed), after the association report has already been printed, so a
failure is visible both in the reported JSON (``"status": "failed"``) and
in the process exit code.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GHERKIN_MODULE = REPO_ROOT / "tests" / "gherkin"


def _env() -> dict[str, str]:
    """Return a subprocess environment scoped to this module's go.mod.

    Matches the ``GOWORK=off`` convention used by
    ``scripts/check_govet.py`` and ``scripts/check_spec_validator.py`` for
    other local Go tool invocations.
    """
    env = os.environ.copy()
    env["GOWORK"] = "off"
    return env


def run(
    features: str,
    out: Path | None,
    module: Path = GHERKIN_MODULE,
) -> int:
    """Run the suite and print/write the association report.

    Returns the test runner's exit code, or 1 if the extraction step
    itself fails (a build or I/O error, not a scenario failure).
    """
    with tempfile.TemporaryDirectory(prefix="protobot-gherkin-") as tmp:
        report = Path(tmp) / "report.json"
        runner = subprocess.run(
            [
                "go",
                "run",
                "./cmd/run-features",
                f"--features={features}",
                f"--report={report}",
            ],
            cwd=str(module),
            env=_env(),
            stdout=sys.stderr,
            stderr=subprocess.STDOUT,
            check=False,
        )
        extractor = subprocess.run(
            [
                "go",
                "run",
                "./cmd/extract-req-tags",
                f"--features={features}",
                f"--report={report}",
            ],
            cwd=str(module),
            env=_env(),
            capture_output=True,
            text=True,
            check=False,
        )

    if extractor.returncode != 0:
        sys.stderr.write(extractor.stderr)
        return 1

    if out is not None:
        try:
            out.write_text(extractor.stdout)
        except OSError as exc:
            sys.stderr.write(f"run_gherkin_tests: failed writing {out}: {exc}\n")
            return 1
    else:
        sys.stdout.write(extractor.stdout)
    return runner.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--features",
        default="features",
        help=(
            "directory or .feature file to run, relative to "
            "tests/gherkin (default: features)"
        ),
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="write the association report JSON here instead of stdout",
    )
    args = parser.parse_args(argv)
    return run(args.features, args.out)


if __name__ == "__main__":
    sys.exit(main())
