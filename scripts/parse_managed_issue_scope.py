"""Parse a managed implementation issue's requirement/dependency scope.

`scripts/coordinator_mutations.py`'s `_issue_body` helper renders a managed
issue's body with `Requirements:` and `Dependencies:` lines (issue #369).
The staged `open-issues.json` snapshot
(`.fullsend/scripts/pre-protobot-coordinator.sh`) now carries each open
issue's `body` (issue #370) so the deterministic admission wrapper
(`scripts/coordinator_admission.py`) can recover a managed issue's scope
without a live GitHub API call or per-issue requirement data in the
coordinator's own proposal.

This is pure, network-free, stdlib-only text parsing -- the same
convention `scripts/verify_harness_digest.py` and
`scripts/verify_evidence_artifact.py` use -- so it is unit-testable in
isolation. The returned dict carries a `status` field so callers can fail
closed instead of treating an unreadable body as an empty scope:

* ``ok`` -- a `Requirements:` line exists and every ID it names matches
  `REQUIREMENT_ID_PATTERN`.
* ``missing_body`` -- the body is absent or empty.
* ``missing_requirements`` -- no `Requirements:` line, or the line names no
  requirement IDs at all.
* ``invalid_requirements`` -- the line names an ID that does not match
  `REQUIREMENT_ID_PATTERN`; the whole scope is discarded (nothing is
  claimed), because a partially valid scope cannot be trusted to exclude
  overlap.

Dependencies are parsed independently of the requirement verdict: a body
with an unusable `Requirements:` line but a readable `Dependencies:` line
still yields its dependency list, so an issue whose scope cannot be
verified can still block its dependents and lie on a dependency cycle.

Requirement IDs are held to the same identifier shape a committed
requirement record uses (`scripts/validate_coordinator_proposal.py`'s
`REQUIREMENT_ID_PATTERN`, which mirrors
`validator/internal/records/records.go`'s requirementIDPattern). An issue
whose scope cannot be parsed must never be treated as holding *no*
requirements -- that is how overlapping work was admitted before (issue
#370 review, B2).

Command line interface (used by `.fullsend/scripts/pre-coordinator-guard.sh`
to reuse this parser from bash):

    python3 scripts/parse_managed_issue_scope.py [--status] [BODY_FILE]

With no `BODY_FILE` the body is read from stdin. The default prints the
`parse_scope()` result as deterministic JSON (sorted keys); `--status`
prints only the `status` string. The exit code is 0 for a readable body
and 2 for an unreadable `BODY_FILE` (including non-UTF-8 bytes); the
body itself is never logged.
"""

from __future__ import annotations

import argparse
import json
import re
import sys

try:
    from validate_coordinator_proposal import REQUIREMENT_ID_PATTERN
except ImportError:  # imported as ``scripts.<module>``
    from scripts.validate_coordinator_proposal import REQUIREMENT_ID_PATTERN

SCOPE_STATUS_OK = "ok"
SCOPE_STATUS_MISSING_BODY = "missing_body"
SCOPE_STATUS_MISSING_REQUIREMENTS = "missing_requirements"
SCOPE_STATUS_INVALID_REQUIREMENTS = "invalid_requirements"

_REQUIREMENTS_LINE_RE = re.compile(r"^Requirements:[ \t]*(.*)$", re.MULTILINE)
_DEPENDENCIES_LINE_RE = re.compile(r"^Dependencies:[ \t]*(.*)$", re.MULTILINE)
_ISSUE_REF_RE = re.compile(r"#(\d+)")


def parse_scope(body: str | None) -> dict:
    """Return the scoped requirement/dependency parse of *body*.

    Returns ``{"requirements": [...], "dependencies": [...], "status":
    "..."}``; see the module docstring for the status values.

    ``requirements`` is the ordered, de-duplicated list of requirement IDs
    from the first `Requirements:` line (empty unless every ID on the line
    matches `REQUIREMENT_ID_PATTERN`). ``dependencies`` is the ordered,
    de-duplicated list of issue numbers (as ``int``) referenced by ``#N`` on
    the first `Dependencies:` line, parsed regardless of the requirement
    verdict; a literal ``none`` (case-insensitive, `_issue_body`'s own
    rendering for an empty list) yields no dependencies. A missing line, an
    empty body, or ``None`` yields an empty list for that field.
    """
    if not body:
        return {
            "requirements": [],
            "dependencies": [],
            "status": SCOPE_STATUS_MISSING_BODY,
        }

    dependencies: list[int] = []
    match = _DEPENDENCIES_LINE_RE.search(body)
    if match:
        line = match.group(1).strip()
        if line.lower() != "none":
            for ref in _ISSUE_REF_RE.findall(line):
                number = int(ref)
                if number not in dependencies:
                    dependencies.append(number)

    requirements: list[str] = []
    match = _REQUIREMENTS_LINE_RE.search(body)
    if match:
        items = [item.strip() for item in match.group(1).split(",")]
        items = [item for item in items if item]
        if not items:
            status = SCOPE_STATUS_MISSING_REQUIREMENTS
        elif any(not REQUIREMENT_ID_PATTERN.match(item) for item in items):
            status = SCOPE_STATUS_INVALID_REQUIREMENTS
        else:
            for item in items:
                if item not in requirements:
                    requirements.append(item)
            status = SCOPE_STATUS_OK
    else:
        status = SCOPE_STATUS_MISSING_REQUIREMENTS

    return {
        "requirements": requirements,
        "dependencies": dependencies,
        "status": status,
    }


def main(argv: list[str] | None = None) -> int:
    """Run the command line interface; see the module docstring."""
    parser = argparse.ArgumentParser(
        description="Parse the requirement/dependency scope of a managed issue body."
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="print only the status string instead of the full JSON result",
    )
    parser.add_argument(
        "body_file",
        nargs="?",
        help="file holding the issue body (default: read stdin)",
    )
    args = parser.parse_args(argv)
    if args.body_file is None:
        body = sys.stdin.read()
    else:
        try:
            with open(args.body_file, encoding="utf-8") as handle:
                body = handle.read()
        except (OSError, UnicodeDecodeError):
            print("error: cannot read the body file", file=sys.stderr)
            return 2
    parsed = parse_scope(body)
    if args.status:
        print(parsed["status"])
    else:
        print(json.dumps(parsed, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
