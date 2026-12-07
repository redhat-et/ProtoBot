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
isolation. A body that does not follow the `_issue_body` convention (a
human-authored issue, or one predating this convention) simply yields an
empty scope; the caller treats that as "no known requirements/dependencies"
rather than an error, since one malformed or hand-written issue must not
fail the whole admission pass.
"""

from __future__ import annotations

import re

_REQUIREMENTS_LINE_RE = re.compile(r"^Requirements:[ \t]*(.*)$", re.MULTILINE)
_DEPENDENCIES_LINE_RE = re.compile(r"^Dependencies:[ \t]*(.*)$", re.MULTILINE)
_ISSUE_REF_RE = re.compile(r"#(\d+)")


def parse_scope(body: str | None) -> dict[str, list]:
    """Return the ``{"requirements": [...], "dependencies": [...]}`` scope.

    ``requirements`` is the ordered, de-duplicated list of requirement IDs
    from the first ``Requirements:`` line. ``dependencies`` is the ordered,
    de-duplicated list of issue numbers (as ``int``) referenced by ``#N`` on
    the first ``Dependencies:`` line; a literal ``none`` (case-insensitive,
    `_issue_body`'s own rendering for an empty list) yields no dependencies.
    A missing line, an empty body, or ``None`` yields an empty list for that
    field.
    """
    if not body:
        return {"requirements": [], "dependencies": []}

    requirements: list[str] = []
    match = _REQUIREMENTS_LINE_RE.search(body)
    if match:
        for item in match.group(1).split(","):
            item = item.strip()
            if item and item not in requirements:
                requirements.append(item)

    dependencies: list[int] = []
    match = _DEPENDENCIES_LINE_RE.search(body)
    if match:
        line = match.group(1).strip()
        if line.lower() != "none":
            for ref in _ISSUE_REF_RE.findall(line):
                number = int(ref)
                if number not in dependencies:
                    dependencies.append(number)

    return {"requirements": requirements, "dependencies": dependencies}
