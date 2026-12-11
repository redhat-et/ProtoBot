#!/usr/bin/env python3
"""Validate a protobot-coordinator agent proposal against its strict schema.

The coordinator agent (`.fullsend/agents/protobot-coordinator.md`,
"Proposal output contract") writes exactly one JSON document describing
grouping, reviewer-routing, gap-accounting, and managed-issue proposals. It
runs with `privilege_levels.runtime: read`: nothing it emits mutates
anything by itself. The trusted post-script
(`.fullsend/scripts/post-protobot-coordinator.sh`) must independently
validate that document's shape before it drives any issue mutation
(Architecture.md, "Repository-owned coordinator and Fullsend
integration", item 5: "Invalid schema permits no assignment, dispatch, or
closure mutations").

This module implements that validation directly against the Python object
the JSON document decodes to, deliberately without the third-party
``jsonschema`` package: `scripts/check_gate_invariant.py` requires every
import reachable from a `language: system` pre-commit hook entry script to
be standard-library or resolve to a repository file, and this module (via
its test, `scripts/test_validate_coordinator_proposal.py`) is exercised
that way, following the precedent set by `scripts/verify_harness_digest.py`
and `scripts/verify_evidence_artifact.py`.

``validate_proposal`` returns a list of human-readable error strings; an
empty list means the proposal is valid. It never raises on malformed input
-- a proposal that is not even a JSON object produces a single top-level
error -- so a caller can always render every diagnostic in one pass rather
than stopping at the first `TypeError`.

This module also holds the canonical `COORDINATION_LABELS` and
`ASSIGNMENT_ACTIVE_LABEL` definitions (issue #1024):
`scripts/coordinator_mutations.py` (issue #369),
`scripts/coordinator_admission.py` (issue #370), and this module itself
previously each defined their own copy, and the copies drifted -- this
module's own `_COORDINATION_LABELS` omitted `ready-to-code`, the label
`scripts/coordinator_admission.py`'s dispatch applies. This module is the
right canonical home: it is the root of the coordinator scripts' internal
import graph (it imports no sibling coordinator module), so
`scripts/parse_managed_issue_scope.py` (which already imports this
module's `REQUIREMENT_ID_PATTERN`), `scripts/coordinator_mutations.py`,
and `scripts/coordinator_admission.py` can all import the labels from here
without an import cycle; the reverse -- defining them in
`scripts/parse_managed_issue_scope.py`, as Architecture.md's sibling
issue first suggested -- would cycle back through this module's own
import of it. Keeping the canonical definition in one of the four
scripts `scripts/test_post_protobot_coordinator.py` and
`scripts/test_pre_coordinator_guard.py` stage into their hermetic
checkouts, rather than a fifth new module, also keeps those tests'
existing file lists -- which neither test's validation criteria permit
changing -- sufficient unmodified.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

# Matches validator/internal/records/records.go's requirementIDPattern, so a
# coordinator proposal is held to the same identifier shape as a committed
# requirement record.
REQUIREMENT_ID_PATTERN = re.compile(r"^REQ-[A-Z][A-Z0-9]*(-[A-Z0-9]+)*-[0-9]{5}$")

# Matches scripts/generate_evidence_report.py's `_SHA_RE`: a 40-character
# SHA-1 or a 64-character SHA-256 commit object id, in lowercase hex.
SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")

SCHEMA_VERSION = 1

# A managed issue carries one of these coordination labels, or
# `ASSIGNMENT_ACTIVE_LABEL`. `ready-to-code` is applied by
# `scripts/coordinator_admission.py`'s dispatch alongside
# `assignment-active`; an issue can be observed holding only
# `ready-to-code` between the two label writes of a dispatch, so it is
# part of this set and not only paired with `assignment-active`. Neither
# constant is used by this module's own validation logic (it validates
# proposal shape, not issue labels) -- they are defined here, the root of
# the coordinator scripts' import graph, so every coordinator script
# importing them gets the same canonical value (issue #1024; see the
# module docstring).
COORDINATION_LABELS = frozenset(
    {"queued", "ready-to-code", "needs-replan", "superseded"}
)

# Applied together with the coordination label `ready-to-code` on dispatch
# (`scripts/coordinator_admission.py`), replacing `queued`. An issue can
# end up carrying only this label if the second label write of a dispatch
# fails, so it is checked independently of `COORDINATION_LABELS` everywhere
# a managed issue is identified.
ASSIGNMENT_ACTIVE_LABEL = "assignment-active"

_DISPOSITIONS = frozenset({"queued", "active", "dependency-blocked", "unassigned"})
_REVIEWER_TOKENS = frozenset({"review-intent-gap", "review-bad-plan"})
_SOURCE_ISSUE_ACTIONS = frozenset({"open", "link"})
_MANAGED_ISSUE_ACTIONS = frozenset(
    {"create", "update", "relabel", "split", "combine", "supersede"}
)
_UNRESOLVED_ITEM_TYPES = frozenset(
    {"requirement", "finding", "managed_issue", "source_issue"}
)
_UNRESOLVED_STATUSES = frozenset({"unresolved", "needs_human_decision"})


def is_managed_issue(labels: set[str]) -> bool:
    """Return whether *labels* marks an issue as managed by the coordinator.

    True when *labels* intersects `COORDINATION_LABELS` or contains
    `ASSIGNMENT_ACTIVE_LABEL`. Callers pass the issue's own label set
    (typically ``set(issue.get("labels") or [])``) rather than the issue
    dict itself, since every call site already holds that set for other
    checks. Not used by this module's own validation logic (see
    `COORDINATION_LABELS`); defined here, the canonical home for the label
    constants it is built from (issue #1024).
    """
    return bool(labels & COORDINATION_LABELS or ASSIGNMENT_ACTIVE_LABEL in labels)


def _is_object(value: Any) -> bool:
    return isinstance(value, dict)


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _is_issue_number(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _reject_unknown_keys(
    obj: dict[str, Any], allowed: frozenset[str], where: str, errors: list[str]
) -> None:
    extra = sorted(set(obj) - allowed)
    if extra:
        errors.append(f"{where}: unexpected field(s) {extra}")


def _require_keys(
    obj: dict[str, Any], required: frozenset[str], where: str, errors: list[str]
) -> None:
    missing = sorted(required - set(obj))
    if missing:
        errors.append(f"{where}: missing required field(s) {missing}")


def _validate_requirements_list(value: Any, where: str, errors: list[str]) -> None:
    if not isinstance(value, list) or not value:
        errors.append(f"{where}: must be a non-empty array of requirement IDs")
        return
    for index, item in enumerate(value):
        if not isinstance(item, str) or not REQUIREMENT_ID_PATTERN.match(item):
            errors.append(f"{where}[{index}]: not a valid requirement ID: {item!r}")


def _validate_dependencies_list(value: Any, where: str, errors: list[str]) -> None:
    if not isinstance(value, list):
        errors.append(f"{where}: must be an array of issue numbers")
        return
    for index, item in enumerate(value):
        if not _is_issue_number(item):
            errors.append(f"{where}[{index}]: not a positive issue number: {item!r}")


def _validate_evidence_links_list(value: Any, where: str, errors: list[str]) -> None:
    if not isinstance(value, list):
        errors.append(f"{where}: must be an array of strings")
        return
    for index, item in enumerate(value):
        if not _is_nonempty_str(item):
            errors.append(f"{where}[{index}]: must be a non-empty string")


def _validate_issue_number_list(
    value: Any, where: str, errors: list[str], min_items: int
) -> None:
    if not isinstance(value, list) or len(value) < min_items:
        errors.append(
            f"{where}: must be an array of at least {min_items} issue number(s)"
        )
        return
    for index, item in enumerate(value):
        if not _is_issue_number(item):
            errors.append(f"{where}[{index}]: not a positive issue number: {item!r}")


def _validate_resulting_issue(obj: Any, where: str, errors: list[str]) -> None:
    if not _is_object(obj):
        errors.append(f"{where}: must be an object")
        return
    allowed = frozenset(
        {
            "intent",
            "requirements",
            "dependencies",
            "coordination_label",
            "evidence_links",
        }
    )
    _reject_unknown_keys(obj, allowed, where, errors)
    _require_keys(obj, allowed, where, errors)
    if "intent" in obj and not _is_nonempty_str(obj["intent"]):
        errors.append(f"{where}.intent: must be a non-empty string")
    if "requirements" in obj:
        _validate_requirements_list(
            obj["requirements"], f"{where}.requirements", errors
        )
    if "dependencies" in obj:
        _validate_dependencies_list(
            obj["dependencies"], f"{where}.dependencies", errors
        )
    if "evidence_links" in obj:
        _validate_evidence_links_list(
            obj["evidence_links"], f"{where}.evidence_links", errors
        )
    if "coordination_label" in obj and obj["coordination_label"] != "queued":
        errors.append(f"{where}.coordination_label: must be 'queued'")


def _validate_resulting_issues_list(
    value: Any, where: str, errors: list[str], min_items: int
) -> None:
    if not isinstance(value, list) or len(value) < min_items:
        errors.append(
            f"{where}: must be an array of at least {min_items} resulting issue(s)"
        )
        return
    for index, item in enumerate(value):
        _validate_resulting_issue(item, f"{where}[{index}]", errors)


def _validate_reviewer_routing_entry(obj: Any, where: str, errors: list[str]) -> None:
    if not _is_object(obj):
        errors.append(f"{where}: must be an object")
        return
    base_required = {"token", "pull_request", "review_comment_url"}
    if "token" not in obj or obj["token"] not in _REVIEWER_TOKENS:
        errors.append(f"{where}.token: must be one of {sorted(_REVIEWER_TOKENS)}")
        return
    if not _is_issue_number(obj.get("pull_request")):
        errors.append(f"{where}.pull_request: must be a positive pull request number")
    if not _is_nonempty_str(obj.get("review_comment_url")):
        errors.append(f"{where}.review_comment_url: must be a non-empty string")

    if obj["token"] == "review-intent-gap":
        allowed = frozenset(
            base_required | {"source_issue_action", "linked_source_issue", "summary"}
        )
        _reject_unknown_keys(obj, allowed, where, errors)
        _require_keys(obj, allowed, where, errors)
        action = obj.get("source_issue_action")
        if action not in _SOURCE_ISSUE_ACTIONS:
            errors.append(
                f"{where}.source_issue_action: must be one of {sorted(_SOURCE_ISSUE_ACTIONS)}"
            )
        else:
            linked = obj.get("linked_source_issue")
            if action == "open" and linked is not None:
                errors.append(
                    f"{where}.linked_source_issue: must be null when action is 'open'"
                )
            if action == "link" and not _is_issue_number(linked):
                errors.append(
                    f"{where}.linked_source_issue: must be a positive issue number when "
                    "action is 'link'"
                )
        if not _is_nonempty_str(obj.get("summary")):
            errors.append(f"{where}.summary: must be a non-empty string")
    else:  # review-bad-plan
        allowed = frozenset(base_required | {"managed_issue", "replan_summary"})
        _reject_unknown_keys(obj, allowed, where, errors)
        _require_keys(obj, allowed, where, errors)
        if not _is_issue_number(obj.get("managed_issue")):
            errors.append(f"{where}.managed_issue: must be a positive issue number")
        if not _is_nonempty_str(obj.get("replan_summary")):
            errors.append(f"{where}.replan_summary: must be a non-empty string")


def _validate_gap_accounting_entry(obj: Any, where: str, errors: list[str]) -> None:
    if not _is_object(obj):
        errors.append(f"{where}: must be an object")
        return
    allowed = frozenset(
        {"requirement_id", "disposition", "managed_issue", "blocking_issue", "note"}
    )
    required = frozenset(
        {"requirement_id", "disposition", "managed_issue", "blocking_issue"}
    )
    _reject_unknown_keys(obj, allowed, where, errors)
    _require_keys(obj, required, where, errors)

    requirement_id = obj.get("requirement_id")
    if not isinstance(requirement_id, str) or not REQUIREMENT_ID_PATTERN.match(
        requirement_id
    ):
        errors.append(
            f"{where}.requirement_id: not a valid requirement ID: {requirement_id!r}"
        )

    disposition = obj.get("disposition")
    if disposition not in _DISPOSITIONS:
        errors.append(f"{where}.disposition: must be one of {sorted(_DISPOSITIONS)}")
        return

    managed_issue = obj.get("managed_issue")
    blocking_issue = obj.get("blocking_issue")
    note = obj.get("note")

    if disposition == "unassigned":
        if managed_issue is not None:
            errors.append(
                f"{where}.managed_issue: must be null when disposition is 'unassigned'"
            )
        if blocking_issue is not None:
            errors.append(
                f"{where}.blocking_issue: must be null when disposition is 'unassigned'"
            )
        if not _is_nonempty_str(note):
            errors.append(
                f"{where}.note: required (non-empty) when disposition is 'unassigned'"
            )
    elif disposition == "dependency-blocked":
        if not _is_issue_number(managed_issue):
            errors.append(
                f"{where}.managed_issue: must be a positive issue number when disposition "
                "is 'dependency-blocked'"
            )
        if not _is_issue_number(blocking_issue):
            errors.append(
                f"{where}.blocking_issue: must be a positive issue number when disposition "
                "is 'dependency-blocked'"
            )
        if not _is_nonempty_str(note):
            errors.append(
                f"{where}.note: required (non-empty) when disposition is 'dependency-blocked'"
            )
    else:  # queued or active
        if not _is_issue_number(managed_issue):
            errors.append(
                f"{where}.managed_issue: must be a positive issue number when disposition "
                f"is '{disposition}'"
            )
        if blocking_issue is not None:
            errors.append(
                f"{where}.blocking_issue: must be null when disposition is '{disposition}'"
            )
    if note is not None and not isinstance(note, str):
        errors.append(f"{where}.note: must be a string when present")


def _validate_managed_issue_proposal(obj: Any, where: str, errors: list[str]) -> None:
    if not _is_object(obj):
        errors.append(f"{where}: must be an object")
        return
    action = obj.get("action")
    if action not in _MANAGED_ISSUE_ACTIONS:
        errors.append(
            f"{where}.action: must be one of {sorted(_MANAGED_ISSUE_ACTIONS)}"
        )
        return

    if action in ("create", "update"):
        allowed = frozenset(
            {
                "action",
                "issue",
                "intent",
                "requirements",
                "dependencies",
                "coordination_label",
                "evidence_links",
                "rationale",
            }
        )
        _reject_unknown_keys(obj, allowed, where, errors)
        _require_keys(obj, allowed, where, errors)
        if action == "create" and obj.get("issue") is not None:
            errors.append(f"{where}.issue: must be null when action is 'create'")
        if action == "update" and not _is_issue_number(obj.get("issue")):
            errors.append(
                f"{where}.issue: must be a positive issue number when action is 'update'"
            )
        if not _is_nonempty_str(obj.get("intent")):
            errors.append(f"{where}.intent: must be a non-empty string")
        if "requirements" in obj:
            _validate_requirements_list(
                obj["requirements"], f"{where}.requirements", errors
            )
        if "dependencies" in obj:
            _validate_dependencies_list(
                obj["dependencies"], f"{where}.dependencies", errors
            )
        if "evidence_links" in obj:
            _validate_evidence_links_list(
                obj["evidence_links"], f"{where}.evidence_links", errors
            )
        if obj.get("coordination_label") != "queued":
            errors.append(f"{where}.coordination_label: must be 'queued'")
        if not _is_nonempty_str(obj.get("rationale")):
            errors.append(f"{where}.rationale: must be a non-empty string")
    elif action == "relabel":
        # Intent/requirements/dependencies/evidence_links must be omitted
        # entirely: see .fullsend/README.md's documented scope decision --
        # "echoed unchanged" is not checkable without the issue body, which
        # the staged snapshot does not carry, so this validator requires
        # omission instead.
        allowed = frozenset({"action", "issue", "coordination_label", "rationale"})
        _reject_unknown_keys(obj, allowed, where, errors)
        _require_keys(obj, allowed, where, errors)
        if not _is_issue_number(obj.get("issue")):
            errors.append(f"{where}.issue: must be a positive issue number")
        if obj.get("coordination_label") != "needs-replan":
            errors.append(f"{where}.coordination_label: must be 'needs-replan'")
        if not _is_nonempty_str(obj.get("rationale")):
            errors.append(f"{where}.rationale: must be a non-empty string")
    elif action == "split":
        allowed = frozenset({"action", "issue", "resulting_issues", "rationale"})
        _reject_unknown_keys(obj, allowed, where, errors)
        _require_keys(obj, allowed, where, errors)
        if not _is_issue_number(obj.get("issue")):
            errors.append(f"{where}.issue: must be a positive issue number")
        _validate_resulting_issues_list(
            obj.get("resulting_issues"),
            f"{where}.resulting_issues",
            errors,
            min_items=2,
        )
        if not _is_nonempty_str(obj.get("rationale")):
            errors.append(f"{where}.rationale: must be a non-empty string")
    elif action == "combine":
        allowed = frozenset(
            {"action", "source_issues", "resulting_issues", "rationale"}
        )
        _reject_unknown_keys(obj, allowed, where, errors)
        _require_keys(obj, allowed, where, errors)
        _validate_issue_number_list(
            obj.get("source_issues"), f"{where}.source_issues", errors, min_items=2
        )
        _validate_resulting_issues_list(
            obj.get("resulting_issues"),
            f"{where}.resulting_issues",
            errors,
            min_items=1,
        )
        if not _is_nonempty_str(obj.get("rationale")):
            errors.append(f"{where}.rationale: must be a non-empty string")
    else:  # supersede
        allowed = frozenset(
            {"action", "issue", "coordination_label", "replacement_issues", "rationale"}
        )
        _reject_unknown_keys(obj, allowed, where, errors)
        _require_keys(obj, allowed, where, errors)
        if not _is_issue_number(obj.get("issue")):
            errors.append(f"{where}.issue: must be a positive issue number")
        if obj.get("coordination_label") != "superseded":
            errors.append(f"{where}.coordination_label: must be 'superseded'")
        _validate_issue_number_list(
            obj.get("replacement_issues"),
            f"{where}.replacement_issues",
            errors,
            min_items=1,
        )
        if not _is_nonempty_str(obj.get("rationale")):
            errors.append(f"{where}.rationale: must be a non-empty string")


def _validate_unresolved_item(obj: Any, where: str, errors: list[str]) -> None:
    if not _is_object(obj):
        errors.append(f"{where}: must be an object")
        return
    allowed = frozenset({"item_type", "reference", "status", "details"})
    _reject_unknown_keys(obj, allowed, where, errors)
    _require_keys(obj, allowed, where, errors)
    if obj.get("item_type") not in _UNRESOLVED_ITEM_TYPES:
        errors.append(
            f"{where}.item_type: must be one of {sorted(_UNRESOLVED_ITEM_TYPES)}"
        )
    if not _is_nonempty_str(obj.get("reference")):
        errors.append(f"{where}.reference: must be a non-empty string")
    if obj.get("status") not in _UNRESOLVED_STATUSES:
        errors.append(f"{where}.status: must be one of {sorted(_UNRESOLVED_STATUSES)}")
    if not _is_nonempty_str(obj.get("details")):
        errors.append(f"{where}.details: must be a non-empty string")


def validate_proposal(data: Any) -> list[str]:
    """Return a list of validation errors for *data*; empty means valid.

    *data* is the Python object a coordinator proposal document decodes to
    (see `.fullsend/agents/protobot-coordinator.md`, "Proposal output
    contract"). This never raises: malformed input produces diagnostics,
    not an exception, so every problem can be reported in one pass.
    """
    errors: list[str] = []
    if not _is_object(data):
        return ["proposal: top-level document must be a JSON object"]

    allowed = frozenset(
        {
            "schema_version",
            "evaluated_main_sha",
            "partial",
            "partial_reason",
            "reviewer_routing",
            "gap_accounting",
            "managed_issue_proposals",
            "unresolved_items",
        }
    )
    _reject_unknown_keys(data, allowed, "proposal", errors)
    _require_keys(data, allowed, "proposal", errors)

    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"proposal.schema_version: must be {SCHEMA_VERSION}")

    sha = data.get("evaluated_main_sha")
    if not isinstance(sha, str) or not SHA_PATTERN.match(sha):
        errors.append(
            "proposal.evaluated_main_sha: must be a 40- or 64-character hex SHA"
        )

    partial = data.get("partial")
    if not isinstance(partial, bool):
        errors.append("proposal.partial: must be a boolean")
        partial = None
    partial_reason = data.get("partial_reason")
    if partial is True and not _is_nonempty_str(partial_reason):
        errors.append(
            "proposal.partial_reason: required (non-empty) when partial is true"
        )
    if partial is False and partial_reason is not None:
        errors.append("proposal.partial_reason: must be null when partial is false")

    reviewer_routing = data.get("reviewer_routing")
    if not isinstance(reviewer_routing, list):
        errors.append("proposal.reviewer_routing: must be an array")
    else:
        for index, entry in enumerate(reviewer_routing):
            _validate_reviewer_routing_entry(
                entry, f"proposal.reviewer_routing[{index}]", errors
            )

    gap_accounting = data.get("gap_accounting")
    if not isinstance(gap_accounting, list):
        errors.append("proposal.gap_accounting: must be an array")
    else:
        for index, entry in enumerate(gap_accounting):
            _validate_gap_accounting_entry(
                entry, f"proposal.gap_accounting[{index}]", errors
            )

    managed_issue_proposals = data.get("managed_issue_proposals")
    if not isinstance(managed_issue_proposals, list):
        errors.append("proposal.managed_issue_proposals: must be an array")
    else:
        for index, entry in enumerate(managed_issue_proposals):
            _validate_managed_issue_proposal(
                entry, f"proposal.managed_issue_proposals[{index}]", errors
            )

    unresolved_items = data.get("unresolved_items")
    if not isinstance(unresolved_items, list):
        errors.append("proposal.unresolved_items: must be an array")
    else:
        for index, entry in enumerate(unresolved_items):
            _validate_unresolved_item(
                entry, f"proposal.unresolved_items[{index}]", errors
            )

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "proposal", type=Path, help="path to the coordinator proposal JSON document"
    )
    args = parser.parse_args(argv)

    try:
        raw = args.proposal.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"error: could not read {args.proposal}: {exc}", file=sys.stderr)
        return 1

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"error: {args.proposal} is not valid JSON: {exc}", file=sys.stderr)
        return 1

    errors = validate_proposal(data)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        return 1

    print("OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
