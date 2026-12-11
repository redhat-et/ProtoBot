#!/usr/bin/env python3
"""Discover and verify source-ask requirement claims for the coordinator.

docs/architecture.md "Source provenance" requires that every source ask in
a specification pull request's source-ask checklist map to a new or
existing active requirement, or to an explicit human-approved exclusion.
This module implements the requirement half of that mapping; the exclusion
half lives in ``scripts/verify_source_exclusions.py``. Issue #983 groups
REQ-COORD-00022, REQ-COORD-00023, REQ-COORD-00024, and REQ-COORD-00034;
this module serves the source-issue closure requirements, REQ-COORD-00024
and REQ-COORD-00034.

Checklist convention (also documented in ``.fullsend/README.md``,
"Source-ask requirement verification and source-issue closure"): a
specification pull request records its source-ask checklist as a GitHub
task list in the pull request body. An item mapping an ask to one or more
requirements follows this line shape, naming an ask ID, the ask text, and
the requirement IDs that deliver the ask:

    - [ ] ASK-2: Add bulk export -- requirements: REQ-COORD-00022, REQ-COORD-00023

The marker keyword is ``requirements:``. The singular ``requirement:`` is
also accepted, so one checklist convention covers both; an em dash, a
hyphen, or a run of hyphens MUST separate the ask text from the marker.
The ask-ID pattern is the exclusion form's ``ASK-...``. Items that map an
ask to an exclusion instead are not this module's concern; only
requirements-mapped lines are extracted. A pull request's
``Closes #N`` / ``Fixes #N`` / ``Related to #N`` reference supplies the
source issue number recorded alongside each of its requirement claims.

Discovery scope: callers feed this module the merged pull request list
(bounding the asks eligible for verification) and, separately, the open
pull request list with ``open_pr`` marked on every candidate, only to
preserve uncovered asks. Unlike exclusion claims, a requirements-mapped
claim carries no human-approval artifact: the only authority behind
attributing an ask to a source issue is the ``Closes #N`` text in the
claimant's own pull request body. Accepting such claims from open pull
requests would let an unprivileged contributor attribute asks to an
arbitrary source issue and close it. Merged pull requests passed through
the repository's merge gate, so the merge is the authorization for a
claim's attribution; open-PR candidates are enumerated in the inventory
but are never verified, whatever the evidence report says. The open list
matters so that an open specification pull request carrying an approved
but unmapped ask is not silently dropped from the inventory: its ask is
recorded as unverified, which withholds closure (REQ-COORD-00024).
Exclusion discovery keeps the combined open+merged list because each
exclusion claim is authorized by a verified human approval. The preflight
(``.fullsend/scripts/pre-protobot-coordinator.sh``) runs a bounded,
completeness-checked search for merged pull requests whose body mentions
ASK- and feeds that list to requirements discovery. When the merged-PR
search fails, the preflight stages no inventory file at all and
source-issue closure fails closed for that run (admission emits no
source-completion candidates); see the preflight's own comments.

Verification semantics (the "independent reviewer" clause of
REQ-COORD-00024 and REQ-COORD-00034, maintainer-approved): an ask counts
as verified when EVERY requirement ID it names is ``passing`` in a
``complete`` latest-main evidence report -- the report the preflight
already staged as ``evidence-report.json``. A failing, missing, or
skipped per-requirement status, an incomplete report, or a zero or
malformed requirement ID list means the ask is not verified. The
coordinator agent's assertion that an ask is satisfied is never
consulted; only the staged evidence report is.

Inventory-driven fail-closed (maintainer-approved): ``verify`` mode can
write an inventory listing EVERY item it discovered -- requirements-mapped
and unrecognized alike -- with a per-item verdict, so a sound closure
decision ("every approved ask is covered") sees unverified asks instead of
dropping them. The preflight
merges the requirement inventory with the exclusion inventory into one
staged ``source-ask-inventory.json``; a source issue closes only when
every inventory entry naming it is verified. A missing inventory file
disables source-issue closure for the run (admission fails closed and
notes it); it never blocks the run. A malformed inventory, or one
carrying an unattributable ask, additionally withholds every admission
closure candidate that asserts adequacy (``completion`` and
``source-completion``).

This module is pure and network-free -- the same split the sibling
``verify_source_exclusions.py``, ``verify_harness_digest.py`` and
``verify_evidence_artifact.py`` modules use -- so it can be unit tested
without a GitHub API double. The calling shell script
(``.fullsend/scripts/pre-protobot-coordinator.sh``) does the ``gh api``
calls; this module parses checklist items and judges them against the
already-staged evidence report.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

try:
    from validate_coordinator_proposal import REQUIREMENT_ID_PATTERN
except ImportError:  # imported as ``scripts.<module>``
    from scripts.validate_coordinator_proposal import REQUIREMENT_ID_PATTERN

try:
    from coordinator_admission import passing_requirement_ids as _passing_ids
    from verify_source_exclusions import (
        LINE_SPLIT_RE,
        parse_source_issue,
        split_ask_line,
    )
    from verify_source_exclusions import (
        parse_checklist_item_lines as _exclusion_item_lines,
    )
except ImportError:  # imported as ``scripts.<module>``
    from scripts.coordinator_admission import passing_requirement_ids as _passing_ids
    from scripts.verify_source_exclusions import (
        LINE_SPLIT_RE,
        parse_source_issue,
        split_ask_line,
    )
    from scripts.verify_source_exclusions import (
        parse_checklist_item_lines as _exclusion_item_lines,
    )

# A GitHub task-list line naming an ask ID, its text, and requirement IDs.
# The line is parsed by the shared linear scanner in
# ``scripts/verify_source_exclusions.py`` (adversarial pull request bodies
# must not stall the trusted preflight): the ask text is captured
# line-bounded up to the "requirements:" marker (the singular
# "requirement:" is accepted too); the separator is mandatory (an em dash,
# a hyphen, or a run of hyphens). Optional indentation and optional
# blockquoting are accepted, so nested checklist items are recognized
# too. Tokens outside the requirement-ID shape are diagnosed as malformed
# and fail verification loudly; no character class gates which lines are
# treated as requirements-mapped beyond the marker scanner itself.
_REQUIREMENTS_KEYWORDS = ("requirements:", "requirement:")


def parse_checklist_items(pr_body: str | None) -> list[dict[str, Any]]:
    """Return the requirements-mapped source-ask checklist items in *pr_body*.

    Each returned item carries ``ask_id``, the stripped ``ask_text``,
    ``requirement_ids`` (ordered, duplicates preserved, tokens
    upper-cased), and ``malformed_ids`` (tokens that do not match
    ``REQUIREMENT_ID_PATTERN``). An item naming no parseable requirement
    ID at all (for example ``requirements: ,,,``) is returned with an
    empty ``requirement_ids`` list so the inventory can enumerate it.

    A task-list line naming an ASK- ID that maps to neither a requirement
    (this module's form) nor an exclusion (the sibling module's form) is
    returned with ``unrecognized: True`` so the inventory enumerates it as
    unverified; an approved ask the checklist maps to nothing must never
    be invisible to closure.
    """
    body = pr_body or ""
    items: list[dict[str, Any]] = []
    lines = LINE_SPLIT_RE.split(body)
    # Lines the exclusion discovery consumes are covered there; skip them
    # here too, so a double-marker line (a requirements marker followed by
    # an exclusion marker) yields only the exclusion claim. Coverage is
    # tracked per line, not per ask ID: two checklist lines may name the
    # same ask ID (for example an exclusion-mapped line and an unmapped
    # duplicate), and dropping the uncovered twin would silently hide an
    # approved ask from the closure decision.
    exclusion_line_indexes = {index for index, _ in _exclusion_item_lines(body)}
    covered_line_indexes: set[int] = set()
    for index, line in enumerate(lines):
        if index in exclusion_line_indexes:
            continue
        parts = split_ask_line(line, _REQUIREMENTS_KEYWORDS)
        if parts is None:
            continue
        ask_id, ask_text, remainder = parts
        covered_line_indexes.add(index)
        tokens = re.split(r"[,\s]+", remainder)
        tokens = [token.upper() for token in tokens if token.strip()]
        requirement_ids = list(tokens)
        malformed_ids = [
            token for token in tokens if not REQUIREMENT_ID_PATTERN.match(token)
        ]
        items.append(
            {
                "ask_id": ask_id,
                "ask_text": ask_text,
                "requirement_ids": requirement_ids,
                "malformed_ids": malformed_ids,
                "unrecognized": False,
            }
        )
    # Every ASK- task line not covered above is enumerated as
    # unrecognized so an approved ask the checklist maps to nothing is
    # never invisible to closure.
    for index, line in enumerate(lines):
        if index in covered_line_indexes or index in exclusion_line_indexes:
            continue
        ask_id, ask_text = _any_ask_line(line)
        if ask_id is None:
            continue
        items.append(
            {
                "ask_id": ask_id,
                "ask_text": ask_text,
                "requirement_ids": [],
                "malformed_ids": [],
                "unrecognized": True,
            }
        )
    return items


_ANY_ASK_LINE_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)*-\s*\[[ xX]\]\s*(?P<ask_id>ASK-[^\s:]+):(?P<ask_text>[^\n]*)$"
)


def _any_ask_line(line: str) -> tuple[str | None, str]:
    """Return ``(ask_id, ask_text)`` for any ASK- task line, else ``(None, "")``."""
    match = _ANY_ASK_LINE_RE.match(line.rstrip("\r"))
    if not match:
        return None, ""
    return match.group("ask_id"), match.group("ask_text").strip()


def discover_candidates(
    pull_requests: list[dict[str, Any]], open_pr: bool = False
) -> list[dict[str, Any]]:
    """Return one requirement candidate per checklist item across *pull_requests*.

    Each item of *pull_requests* needs ``number`` and ``body`` (the raw
    pull request body text -- not the trimmed shape
    `open-pull-requests.json` otherwise stages). Items naming no
    parseable requirement ID are returned as well, so the inventory
    enumerates them with ``verified: false``.

    ``open_pr=True`` marks every candidate with ``open_pr: true``: the
    candidates are enumerated (so uncovered asks from an open pull request
    reach the inventory) but ``verify_candidates`` never verifies them
    (attributing an ask to a source issue requires merge authority).
    """
    candidates: list[dict[str, Any]] = []
    for pull_request in pull_requests:
        body = pull_request.get("body") or ""
        source_issue = parse_source_issue(body)
        for item in parse_checklist_items(body):
            candidate = {
                "pull_request": pull_request.get("number"),
                "source_issue": source_issue,
                "ask_id": item["ask_id"],
                "ask_text": item["ask_text"],
                "requirement_ids": item["requirement_ids"],
                "malformed_ids": item["malformed_ids"],
                "unrecognized": item["unrecognized"],
            }
            if open_pr:
                candidate["open_pr"] = True
            if pull_request.get("post_merge_edit"):
                candidate["post_merge_edit"] = True
            candidates.append(candidate)
    return candidates


def _passing_requirement_ids(evidence_report: object) -> set[str]:
    """Return the requirement IDs with adequate passing evidence.

    Reuses ``scripts/coordinator_admission.py``'s ``passing_requirement_ids``:
    only a ``complete`` report carries passing evidence; every other report
    is unknown and supports nothing. Fails closed (empty set) on any
    unexpected shape, never on a verdict of adequate evidence.
    """
    try:
        return _passing_ids(
            evidence_report if isinstance(evidence_report, dict) else {}
        )
    except (KeyError, TypeError, AttributeError):
        return set()


def _entry(candidate: dict[str, Any], verified: bool, reason: str) -> dict[str, Any]:
    return {
        "source_issue": candidate.get("source_issue"),
        "pull_request": candidate.get("pull_request"),
        "ask_id": candidate.get("ask_id"),
        "ask_text": candidate.get("ask_text"),
        "kind": "requirements",
        "requirements": list(candidate.get("requirement_ids") or []),
        "verified": verified,
        "reason": reason,
    }


def verify_candidates(
    candidates: list[dict[str, Any]], evidence_report: object
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split *candidates* into ``(verified, unverified)`` staged-entry lists.

    An entry is verified only when the evidence report is complete and
    every requirement ID the ask names is ``passing`` in it. A failing
    per-requirement status, an incomplete report, malformed IDs, an empty
    ID list, or a well-formed yet unknown ID all mean unverified; the
    coordinator agent's own assertions are never consulted. The entries
    carry the same shape in both lists; ``verified`` and ``reason`` carry
    the verdict.
    """
    if not isinstance(evidence_report, dict):
        unreadable = True
        report_complete = False
    else:
        unreadable = False
        report_complete = evidence_report.get("status") == "complete"
    passing = _passing_requirement_ids(evidence_report)
    verified: list[dict[str, Any]] = []
    unverified: list[dict[str, Any]] = []
    for candidate in candidates:
        if candidate.get("post_merge_edit"):
            unverified.append(
                _entry(
                    candidate,
                    False,
                    "pull request body was edited after merge; the claims are not authorized",
                )
            )
            continue
        if candidate.get("open_pr"):
            unverified.append(
                _entry(
                    candidate,
                    False,
                    "requirements claim from an open pull request; "
                    "attribution requires merge",
                )
            )
            continue
        if not report_complete:
            reason = (
                "evidence report could not be read; unknown cannot support closure"
                if unreadable
                else "evidence report is not complete; unknown cannot support closure"
            )
            entry = _entry(candidate, False, reason)
            unverified.append(entry)
            continue
        if candidate.get("unrecognized"):
            unverified.append(
                _entry(
                    candidate,
                    False,
                    "ask names neither requirements nor an exclusion",
                )
            )
            continue
        malformed_ids = candidate.get("malformed_ids") or []
        if malformed_ids:
            entry = _entry(
                candidate,
                False,
                f"malformed requirement ID(s): {', '.join(malformed_ids)}",
            )
            unverified.append(entry)
            continue
        requirement_ids = list(candidate.get("requirement_ids") or [])
        if not requirement_ids:
            unverified.append(_entry(candidate, False, "no requirement IDs named"))
            continue
        missing = sorted({rid for rid in requirement_ids if rid not in passing})
        if missing:
            entry = _entry(
                candidate,
                False,
                "requirement(s) not passing in the latest-main evidence report: "
                + ", ".join(missing),
            )
            unverified.append(entry)
            continue
        verified.append(_entry(candidate, True, ""))
    return verified, unverified


def _read_json_file(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json_file(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="mode", required=True)

    discover_parser = subparsers.add_parser(
        "discover",
        help="Extract requirements-mapped and unmapped ASK- checklist items from pull request bodies",
    )
    discover_parser.add_argument(
        "pull_requests", type=Path, help="JSON array of {number, body}"
    )
    discover_parser.add_argument(
        "--out", type=Path, required=True, help="Where to write discovered candidates"
    )
    discover_parser.add_argument(
        "--open-pr",
        action="store_true",
        help="Mark every candidate as an open pull request claim (never verified)",
    )

    verify_parser = subparsers.add_parser(
        "verify", help="Verify discovered requirement candidates"
    )
    verify_parser.add_argument(
        "candidates", type=Path, help="JSON array of discovered candidates"
    )
    verify_parser.add_argument(
        "--evidence-report",
        type=Path,
        required=True,
        help="The staged latest-main evidence report (evidence-report.json)",
    )
    verify_parser.add_argument(
        "--out", type=Path, required=True, help="Verified requirements output"
    )
    verify_parser.add_argument(
        "--inventory-out",
        type=Path,
        required=True,
        help="Inventory output (ALL entries with per-item verdicts)",
    )
    verify_parser.add_argument(
        "--rejected-out",
        type=Path,
        required=True,
        help="Unverified requirement claims output (diagnostics; never staged as verified)",
    )

    args = parser.parse_args(argv)

    if args.mode == "discover":
        pull_requests = _read_json_file(args.pull_requests)
        candidates = discover_candidates(pull_requests, open_pr=args.open_pr)
        _write_json_file(args.out, candidates)
        print(f"Discovered {len(candidates)} source-ask checklist item(s)")
        return 0

    candidates = _read_json_file(args.candidates)
    try:
        evidence_report: object = _read_json_file(args.evidence_report)
    except (OSError, json.JSONDecodeError):
        # Fail closed: an unreadable report means nothing can be verified.
        evidence_report = None
    verified, unverified = verify_candidates(candidates, evidence_report)
    _write_json_file(args.out, verified)
    _write_json_file(args.inventory_out, verified + unverified)
    _write_json_file(args.rejected_out, unverified)
    print(
        f"Verified {len(verified)} requirement mapping(s); rejected {len(unverified)} ask(s)"
    )
    for entry in unverified:
        print(
            "REJECTED source-ask claim (pull_request="
            f"{entry['pull_request']}, ask_id={entry['ask_id']}): {entry['reason']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
