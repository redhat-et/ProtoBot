#!/usr/bin/env python3
"""Discover and verify source-ask exclusion claims for the coordinator.

docs/architecture.md "Source provenance" requires that every source ask in
a specification pull request's source-ask checklist map to a new or
existing active requirement, or to an explicit human-approved exclusion:
"Exclusions link to an explicit GitHub human review or comment that
identifies the exact ask and the exclusion. The link alone is not proof.
The coordinator's trusted preflight ... verifies the linked review through
the GitHub API. It checks the review's content, confirms the author is
human, and confirms the author holds write, maintain, or admin permission.
An author's claim or quoted approval is not sufficient."

Issue #367's preflight originally staged open pull requests and review
comments without looking at a pull request's source-ask checklist; issue
#733 defined the checklist convention and the verification this module
implements, and issue #983 extended the preflight to parse checklists from
open and merged pull requests and stage the per-ask inventory.

Checklist convention (also documented in ``.fullsend/README.md``,
"Source-ask exclusion verification"): a specification pull request records
its source-ask checklist as a GitHub task list in the pull request body.
An item mapping an ask to an exclusion follows this line shape, naming an
ask ID, the ask text, and a link to the GitHub review or comment that
approved the exclusion:

    - [ ] ASK-3: Support bulk import — exclusion: https://github.com/o/r/pull/12#issuecomment-4567

Items mapping an ask to a requirement ID instead are not this module's
concern; only exclusion-linked lines are extracted. A pull request's
``Closes #N`` / ``Fixes #N`` / ``Related to #N`` reference supplies the
source issue number recorded alongside each of its exclusion claims.

This module is pure and network-free -- the same split the sibling
``verify_harness_digest.py`` and ``verify_evidence_artifact.py`` modules
use -- so it can be unit tested without a GitHub API double. The calling
shell script (``.fullsend/scripts/pre-protobot-coordinator.sh``) does the
``gh api`` calls: it fetches each linked review or comment, resolves the
linked author's repository permission, and feeds the results back into this
module's ``verify`` mode as fully populated candidates.

``verify`` mode also accepts an optional ``--inventory-out PATH`` flag
writing EVERY input candidate with a per-item verdict
(``kind: "exclusion"``, ``verified: true|false``, ``reason``). The
preflight uses it to build the staged source-ask inventory that source
issues' closure decisions consume (REQ-COORD-00024, REQ-COORD-00034);
when the flag is absent the output behaviour is unchanged.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

# Ask items are parsed one line at a time, so no pattern ever backtracks
# across the whole pull request body and adversarial bodies cannot stall
# the trusted preflight (the previous whole-body pattern placed a lazy
# `.+?` against `\s*`, which spans newlines, allowing cross-whitespace
# backtracking quadratic to cubic). A task line is `- [ ] ASK-<id>: <text>`
# with optional indentation and optional blockquoting; the ask text and the
# caller's marker are split by one or more em dashes or hyphens (a
# mandatory separator). Optional indentation and optional blockquoting
# are accepted, so nested checklist items are recognized too. The marker
# keyword is located with str.find and the separator is verified by a
# backward scan, so a long dash run with no keyword anywhere is linear in
# the line length.
_TASK_LINE_RE = re.compile(
    r"^[ \t]*(?:>[ \t]*)*-\s*\[[ xX]\]\s*(?P<ask_id>ASK-[^\s:]+):[ \t]*(?P<rest>.*)$"
)
_TRAILING_RULE_CHARS = " \t\u2014-"
_MARKER_DASHES = "\u2014-"
LINE_SPLIT_RE = re.compile(r"\r\n|\r|\n")


def _any_marker_end(rest: str, keywords: tuple[str, ...]) -> int:
    """Return the end index of the last keyword in *keywords* in *rest*."""
    keyword_end = -1
    for keyword in keywords:
        idx = rest.rfind(keyword)
        if idx != -1:
            keyword_end = max(keyword_end, idx + len(keyword))
    return keyword_end


def _last_marker(rest: str, keywords: tuple[str, ...]) -> tuple[int, int] | None:
    """Return (marker_start, keyword_end) of the last valid marker in *rest*, else None."""
    end = _any_marker_end(rest, keywords)
    while end != -1:
        # Find the keyword instance that ends exactly at `end`.
        marker = None
        for keyword in keywords:
            if rest.startswith(keyword, end - len(keyword)):
                idx = end - len(keyword)
                j = idx - 1
                while j >= 0 and rest[j] in " \t":
                    j -= 1
                dash_end = j
                while j >= 0 and rest[j] in _MARKER_DASHES:
                    j -= 1
                if j < dash_end:
                    marker = (j + 1, end)
                    break
        if marker is not None:
            return marker
        # No valid marker here; keep looking at the previous keyword.
        # Search strictly before the rejected occurrence, so an unseparated
        # keyword that ends at `end` is not found again (which would loop
        # forever).
        previous = -1
        for keyword in keywords:
            start = end - len(keyword)
            bound = start if start >= 0 and rest.startswith(keyword, start) else end
            idx = rest.rfind(keyword, 0, bound)
            if idx != -1:
                previous = max(previous, idx + len(keyword))
        end = previous
    return None


def split_ask_line(line: str, keywords: tuple[str, ...]) -> tuple[str, str, str] | None:
    """Split a task line into (ask_id, ask_text, remainder) at the marker.

    Returns ``None`` when the line is not an ASK- task line or carries no
    marker. The marker's separator (one or more em dashes or hyphens) is
    mandatory; the last valid marker on the line is used, so ask text may
    itself contain an em dash followed by a keyword-like word.
    """
    match = _TASK_LINE_RE.match(line.rstrip("\r"))
    if not match:
        return None
    rest = match.group("rest")
    marker = _last_marker(rest, keywords)
    if marker is None:
        return None
    marker_start, keyword_end = marker
    text_part = rest[:marker_start].rstrip(_TRAILING_RULE_CHARS).strip()
    remainder = rest[keyword_end:].strip(" \t")
    if not text_part or not remainder:
        return None
    return match.group("ask_id"), text_part, remainder


# The same closing-keyword vocabulary the code-implementation commit
# convention uses for the issue a pull request's commit body closes.
_CLOSING_ISSUE_RE = re.compile(
    r"(?i)\b(?:closes?|closed|fix(?:es|ed)?|resolves?|resolved)\s*:?\s*#(?P<number>\d+)"
)
_RELATED_ISSUE_RE = re.compile(r"(?i)\brelated to\s*:?\s*#(?P<number>\d+)")

_EXCLUSION_KEYWORDS = (
    "exclud",
    "out of scope",
    "won't implement",
    "wont implement",
    "not required",
    "no requirement",
)

_NEGATION_BEFORE_RE = re.compile(
    r"\b(?:not|never|no|neither|nor|wont|cannot|can't|\w+n't)\s+(?:\w+\s+){0,3}(?:exclud\w*|out of scope)\b",
    re.IGNORECASE,
)
_NEGATION_AFTER_RE = re.compile(
    r"\b(?:exclud\w*|out of scope)(?:\s+\w+){0,2}\s+(?:not\s+(?:approved|accepted|allowed|permitted|granted)|rejected|denied|unapproved|disallowed|refused)\b",
    re.IGNORECASE,
)
_NEGATION_COLON_RE = re.compile(
    r"\b(?:exclud\w*|out of scope)\s*:\s*(?:no|denied|rejected|false)\b",
    re.IGNORECASE,
)

_HUMAN_AUTHOR_TYPE = "User"
_SUFFICIENT_PERMISSIONS = frozenset({"admin", "maintain", "write"})

_REVIEW_COMMENT_URL_RE = re.compile(
    r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)"
    r"/pull/(?P<number>\d+)#discussion_r(?P<id>\d+)$"
)
_ISSUE_COMMENT_URL_RE = re.compile(
    r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)"
    r"/(?:issues|pull)/(?P<number>\d+)#issuecomment-(?P<id>\d+)$"
)
_REVIEW_URL_RE = re.compile(
    r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)"
    r"/pull/(?P<number>\d+)#pullrequestreview-(?P<id>\d+)$"
)
_LINK_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_REVIEW_COMMENT_URL_RE, "review_comment"),
    (_ISSUE_COMMENT_URL_RE, "issue_comment"),
    (_REVIEW_URL_RE, "review"),
)


def matches_ask_id(ask_id: str, text: str) -> bool:
    """Return True if *ask_id* appears as an exact token in *text*."""
    return bool(re.search(rf"(?<![\w-]){re.escape(ask_id)}(?![\w-])", text))


def _has_positive_exclusion(sentence: str) -> bool:
    """Return True if *sentence* contains an un-negated exclusion statement."""
    lowered = sentence.lower()
    if not any(keyword in lowered for keyword in _EXCLUSION_KEYWORDS):
        return False
    return not (
        _NEGATION_BEFORE_RE.search(sentence)
        or _NEGATION_AFTER_RE.search(sentence)
        or _NEGATION_COLON_RE.search(sentence)
    )


def classify_link(url: str | None) -> dict[str, Any] | None:
    """Classify a GitHub permalink as a review comment, issue comment, or review.

    Returns ``None`` when *url* does not match any of the three recognized
    GitHub permalink shapes; an exclusion naming such a link cannot be
    resolved to an API call and so cannot be verified. Otherwise returns a
    dict with ``kind``, ``owner``, ``repo``, ``number`` (the pull request or
    issue number embedded in the URL path), and ``id`` (the comment or
    review ID embedded in the URL fragment).
    """
    candidate = (url or "").strip()
    for pattern, kind in _LINK_PATTERNS:
        match = pattern.match(candidate)
        if match:
            return {
                "kind": kind,
                "owner": match.group("owner"),
                "repo": match.group("repo"),
                "number": int(match.group("number")),
                "id": int(match.group("id")),
            }
    return None


def parse_checklist_item_lines(pr_body: str | None) -> list[tuple[int, dict[str, str]]]:
    """Return ``(line_index, item)`` pairs for the exclusion-linked items.

    ``line_index`` is the index of the source line in
    ``LINE_SPLIT_RE.split(pr_body)``, so callers can track which lines the
    exclusion discovery consumed (a line-position-based coverage set, not
    an ask-ID-based one).
    """
    items: list[tuple[int, dict[str, str]]] = []
    for index, line in enumerate(LINE_SPLIT_RE.split(pr_body or "")):
        parts = split_ask_line(line, ("exclusion:",))
        if parts is None:
            continue
        ask_id, ask_text, remainder = parts
        if not re.fullmatch(r"\S+", remainder):
            continue
        items.append(
            (
                index,
                {
                    "ask_id": ask_id,
                    "ask_text": ask_text,
                    "exclusion_url": remainder,
                },
            )
        )
    return items


def parse_checklist_items(pr_body: str | None) -> list[dict[str, str]]:
    """Return the exclusion-linked source-ask checklist items in *pr_body*."""
    return [item for _, item in parse_checklist_item_lines(pr_body)]


def parse_source_issue(pr_body: str | None) -> int | None:
    """Return the primary closing/related source issue number in *pr_body*.

    Prefers closing issue references (Closes, Fixes, Resolves) over weaker
    'Related to' references when multiple are present. If multiple references
    of the same precedence appear, the first match is used under the convention
    of a single primary source issue per specification pull request.
    """
    text = pr_body or ""
    match = _CLOSING_ISSUE_RE.search(text)
    if match:
        return int(match.group("number"))
    match = _RELATED_ISSUE_RE.search(text)
    return int(match.group("number")) if match else None


def discover_candidates(pull_requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return one exclusion candidate per checklist item across *pull_requests*.

    Each item of *pull_requests* needs ``number`` and ``body`` (the raw pull
    request body text -- not the trimmed shape `open-pull-requests.json`
    otherwise stages). Each returned candidate carries the checklist fields
    plus the link classification (``link_kind``, ``link_owner``,
    ``link_repo``, ``link_number``, ``link_id``; all ``None`` when the
    exclusion URL did not classify), ready for the caller to fetch and feed
    to ``verify_candidates``.
    """
    candidates: list[dict[str, Any]] = []
    for pull_request in pull_requests:
        body = pull_request.get("body") or ""
        source_issue = parse_source_issue(body)
        for item in parse_checklist_items(body):
            link = classify_link(item["exclusion_url"])
            candidates.append(
                {
                    "pull_request": pull_request.get("number"),
                    "source_issue": source_issue,
                    "ask_id": item["ask_id"],
                    "ask_text": item["ask_text"],
                    "exclusion_url": item["exclusion_url"],
                    "link_kind": link["kind"] if link else None,
                    "link_owner": link["owner"] if link else None,
                    "link_repo": link["repo"] if link else None,
                    "link_number": link["number"] if link else None,
                    "link_id": link["id"] if link else None,
                    "post_merge_edit": bool(pull_request.get("post_merge_edit")),
                }
            )
    return candidates


def verify_candidate(
    candidate: dict[str, Any], expected_owner: str, expected_repo: str
) -> tuple[bool, str]:
    """Judge one fetched exclusion candidate; an author's claim is not proof.

    *candidate* holds the checklist fields from ``discover_candidates`` plus
    whatever the caller fetched for the linked review or comment:
    ``comment_body``, ``author_login``, ``author_type`` (the GitHub API
    ``user.type``, e.g. ``"User"`` or ``"Bot"``), and ``permission`` (the
    repository permission level for ``author_login``, e.g. ``"admin"``,
    ``"write"``, ``"read"``, or ``"none"``). Any of these may be missing or
    empty when a ``gh api`` call failed or the link did not classify.

    Returns ``(True, "")`` when every check passes. Otherwise returns
    ``(False, reason)`` -- the exclusion is rejected and must not be staged
    as verified.
    """
    if candidate.get("post_merge_edit"):
        return (
            False,
            "pull request body was edited after merge; the claims are not authorized",
        )
    if not candidate.get("link_kind"):
        return (
            False,
            "exclusion link is missing or is not a recognized GitHub review/comment permalink",
        )
    if (candidate.get("link_owner"), candidate.get("link_repo")) != (
        expected_owner,
        expected_repo,
    ):
        return False, "exclusion link does not point to this repository"
    if candidate.get("pull_request") is None or candidate.get(
        "link_number"
    ) != candidate.get("pull_request"):
        return False, "exclusion link does not point to the claiming pull request"
    comment_body = candidate.get("comment_body")
    if not comment_body:
        return False, "linked review or comment could not be fetched"
    author_type = candidate.get("author_type")
    if author_type != _HUMAN_AUTHOR_TYPE:
        return (
            False,
            f"linked review or comment author is not human (type: {author_type!r})",
        )
    permission = candidate.get("permission")
    if permission not in _SUFFICIENT_PERMISSIONS:
        return (
            False,
            (
                "linked review or comment author lacks write/maintain/admin "
                f"permission (permission: {permission!r})"
            ),
        )
    html_url = candidate.get("html_url")
    if html_url:
        fetched_link = classify_link(html_url)
        if not fetched_link:
            return (
                False,
                "fetched review or comment URL is not a recognized GitHub permalink",
            )
        if (fetched_link["owner"], fetched_link["repo"]) != (
            expected_owner,
            expected_repo,
        ):
            return (
                False,
                "fetched review or comment does not point to this repository",
            )
        if fetched_link["number"] != candidate.get("pull_request"):
            return (
                False,
                "fetched review or comment does not belong to the claiming pull request",
            )
        if candidate.get("link_id") is not None and fetched_link["id"] != candidate.get(
            "link_id"
        ):
            return (
                False,
                "fetched review or comment ID does not match the exclusion link",
            )
    pull_request = candidate.get("pull_request")
    issue_url = candidate.get("issue_url")
    if issue_url:
        expected_issue_url = f"https://api.github.com/repos/{expected_owner}/{expected_repo}/issues/{pull_request}"
        if issue_url != expected_issue_url:
            return (
                False,
                "fetched comment issue_url does not match the claiming pull request",
            )
    pull_request_url = candidate.get("pull_request_url")
    if pull_request_url:
        expected_pr_url = f"https://api.github.com/repos/{expected_owner}/{expected_repo}/pulls/{pull_request}"
        if pull_request_url != expected_pr_url:
            return (
                False,
                "fetched review pull_request_url does not match the claiming pull request",
            )
    ask_id = candidate["ask_id"]
    if not matches_ask_id(ask_id, comment_body):
        return False, "linked review or comment does not name the exact ask"
    sentences = re.split(r"(?:\r?\n)+|(?<=[.!?;])\s+", comment_body)
    has_exclusion_statement = any(
        matches_ask_id(ask_id, sentence) and _has_positive_exclusion(sentence)
        for sentence in sentences
    )
    if not has_exclusion_statement:
        return (
            False,
            "linked review or comment does not state the exclusion for the cited ask",
        )
    return True, ""


def _judge_all(
    candidates: list[dict[str, Any]], expected_owner: str, expected_repo: str
) -> Iterator[tuple[dict[str, Any], bool, str]]:
    """Yield ``(candidate, ok, reason)`` for each candidate, in input order."""
    for candidate in candidates:
        ok, reason = verify_candidate(candidate, expected_owner, expected_repo)
        yield candidate, ok, reason


def inventory_entries(
    candidates: list[dict[str, Any]], expected_owner: str, expected_repo: str
) -> list[dict[str, Any]]:
    """Return every candidate as an inventory entry with its verdict.

    Sound source-issue closure needs the FULL inventory of discovered asks
    (verified and unverified), because the closure decision is "every ask
    covered". Each entry carries ``kind: "exclusion"`` and the per-item
    verdict; unverified items keep their rejection reason for diagnosis.
    """
    entries: list[dict[str, Any]] = []
    for candidate, ok, reason in _judge_all(candidates, expected_owner, expected_repo):
        entries.append(
            {
                "kind": "exclusion",
                "source_issue": candidate.get("source_issue"),
                "pull_request": candidate.get("pull_request"),
                "ask_id": candidate.get("ask_id"),
                "ask_text": candidate.get("ask_text"),
                "link": candidate.get("exclusion_url"),
                "reviewer": candidate.get("author_login"),
                "verified": ok,
                "reason": "" if ok else reason,
            }
        )
    return entries


def verify_candidates(
    candidates: list[dict[str, Any]], expected_owner: str, expected_repo: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split *candidates* into ``(verified, rejected)`` staged-entry lists.

    A verified entry carries exactly the fields the coordinator agent and
    post-script need: ``source_issue``, ``pull_request``, ``ask_id``,
    ``ask_text``, ``link``, and ``reviewer``. A rejected entry carries
    enough to diagnose the rejection without restating the full candidate.
    """
    verified: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    for candidate, ok, reason in _judge_all(candidates, expected_owner, expected_repo):
        if ok:
            verified.append(
                {
                    "source_issue": candidate.get("source_issue"),
                    "pull_request": candidate.get("pull_request"),
                    "ask_id": candidate["ask_id"],
                    "ask_text": candidate["ask_text"],
                    "link": candidate["exclusion_url"],
                    "reviewer": candidate.get("author_login"),
                }
            )
        else:
            rejected.append(
                {
                    "pull_request": candidate.get("pull_request"),
                    "ask_id": candidate.get("ask_id"),
                    "link": candidate.get("exclusion_url"),
                    "reason": reason,
                }
            )
    return verified, rejected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="mode", required=True)

    discover_parser = subparsers.add_parser(
        "discover",
        help="Extract exclusion-linked source-ask checklist items from pull request bodies",
    )
    discover_parser.add_argument(
        "pull_requests", type=Path, help="JSON array of {number, body}"
    )
    discover_parser.add_argument(
        "--out", type=Path, required=True, help="Where to write discovered candidates"
    )

    verify_parser = subparsers.add_parser(
        "verify", help="Verify fetched exclusion candidates"
    )
    verify_parser.add_argument(
        "candidates", type=Path, help="JSON array of fetched candidates"
    )
    verify_parser.add_argument(
        "--expected-owner",
        required=True,
        help="Repository owner an exclusion link must point to",
    )
    verify_parser.add_argument(
        "--expected-repo",
        required=True,
        help="Repository name an exclusion link must point to",
    )
    verify_parser.add_argument(
        "--out", type=Path, required=True, help="Verified exclusions output"
    )
    verify_parser.add_argument(
        "--rejected-out",
        type=Path,
        required=True,
        help="Rejected exclusion claims output (diagnostics; never staged)",
    )
    verify_parser.add_argument(
        "--inventory-out",
        type=Path,
        default=None,
        help="Inventory output (ALL candidates with per-item verdicts); "
        "omitted keeps the previous output behaviour",
    )

    args = parser.parse_args(argv)

    if args.mode == "discover":
        pull_requests = json.loads(args.pull_requests.read_text(encoding="utf-8"))
        candidates = discover_candidates(pull_requests)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(candidates, indent=2) + "\n", encoding="utf-8")
        print(f"Discovered {len(candidates)} exclusion-linked checklist item(s)")
        return 0

    candidates = json.loads(args.candidates.read_text(encoding="utf-8"))
    inventory = inventory_entries(candidates, args.expected_owner, args.expected_repo)
    verified = [
        {
            "source_issue": entry["source_issue"],
            "pull_request": entry["pull_request"],
            "ask_id": entry["ask_id"],
            "ask_text": entry["ask_text"],
            "link": entry["link"],
            "reviewer": entry["reviewer"],
        }
        for entry in inventory
        if entry["verified"]
    ]
    rejected = [
        {
            "pull_request": entry["pull_request"],
            "ask_id": entry["ask_id"],
            "link": entry["link"],
            "reason": entry["reason"],
        }
        for entry in inventory
        if not entry["verified"]
    ]
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(verified, indent=2) + "\n", encoding="utf-8")
    args.rejected_out.parent.mkdir(parents=True, exist_ok=True)
    args.rejected_out.write_text(
        json.dumps(rejected, indent=2) + "\n", encoding="utf-8"
    )
    if args.inventory_out is not None:
        args.inventory_out.parent.mkdir(parents=True, exist_ok=True)
        args.inventory_out.write_text(
            json.dumps(inventory, indent=2) + "\n", encoding="utf-8"
        )
    print(f"Verified {len(verified)} exclusion(s); rejected {len(rejected)}")
    for entry in rejected:
        print(
            "REJECTED exclusion (pull_request="
            f"{entry['pull_request']}, ask_id={entry['ask_id']}): {entry['reason']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
