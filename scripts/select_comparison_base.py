#!/usr/bin/env python3
"""Select the comparison base for the CI gate.

GitHub Actions supplies event fields that identify the approved base for a
change. ``GITHUB_EVENT_NAME`` selects the input to use:

``pull_request``
    ``PULL_REQUEST_BASE_SHA``. When ``HEAD`` is a merge commit (a
    synthetic pull request merge commit checked out by CI), the selected
    ``merge_base`` is ``HEAD^1``, the base branch tip, so the downstream
    diff covers the pull request changes alone. The event base must be
    an ancestor of (or equal to) that first parent, else selection
    fails closed.
``merge_group``
    ``MERGE_GROUP_BASE_SHA``.
``push``
    ``PUSH_BEFORE_SHA``. A push to the default branch uses the exact
    previous tip. Any other branch uses the merge base with ``HEAD``.
    A push to a tag ref (``refs/tags/...``) selects a release base
    instead: a release tag is ``v<major>.<minor>.<patch>``. The highest
    release tag by version order that is an ancestor of ``HEAD`` becomes
    the base (the pushed tag is excluded). A non-release tag, or a
    release tag with no previous release tag, uses the default-branch
    bootstrap base: ``HEAD^1`` when ``HEAD`` is an ancestor of (or equal
    to) ``origin/<default_branch>``, otherwise the merge base of ``HEAD``
    and ``origin/<default_branch>``. The tag base is returned as both
    ``merge_base`` and ``exact_base``. Remote tags are fetched only
    when no local release tag exists.
``workflow_dispatch``
    ``WORKFLOW_DISPATCH_BASE_SHA``, reduced to the merge base with
    ``HEAD``.

``merge_base``
    A revision whose merge base with ``HEAD`` is the comparison base. Used
    for every event except a push to the default branch and a
    ``pull_request`` event whose ``HEAD`` is a merge commit; there the base
    branch tip ``HEAD^1`` is the comparison base directly.
``exact_base``
    The exact comparison revision. Used for a push to the default branch, where
    the previous tip is compared directly, so a history rewrite cannot hide
    approved text behind an earlier merge base. A tag push returns the same
    selected commit as both ``exact_base`` and ``merge_base``.

Each event base is validated and reduced to ``git merge-base <base> HEAD``,
except for the default-branch push, which uses the exact previous tip and
fails when git cannot provide that commit, a tag push, which selects its
comparison commit directly, and a ``pull_request`` event whose ``HEAD`` is
a merge commit, which selects ``HEAD^1`` so the diff covers the pull
request changes alone. Any other or missing event fails
closed and names ``GITHUB_EVENT_NAME``. A missing required base is an error.
A selected base that equals ``HEAD`` fails closed for every event, never a
silent self-comparison.

Commit SHA inputs are validated against the object-ID format and checked
for presence in the checkout before they reach git, and error text is
escaped before it is emitted as a GitHub Actions annotation.

Inputs come from the environment:

``DEFAULT_BRANCH``
    Default branch name from the event. Falls back to ``main``.
``GITHUB_EVENT_NAME``
    Name of the event that triggered the workflow. Required.
``PULL_REQUEST_BASE_SHA``, ``MERGE_GROUP_BASE_SHA``, ``PUSH_BEFORE_SHA``
    Event base fields. Unset or empty when the event does not supply them.
``WORKFLOW_DISPATCH_BASE_SHA``
    The required ``base_sha`` input for a ``workflow_dispatch`` run.
``GITHUB_REF``
    Checked-out ref, used to tell a default-branch push from another push,
    and a tag push from a branch push.
``GITHUB_OUTPUT``
    When set, the step outputs are appended to that file. Otherwise they are
    written to standard output.

The checkout must be the working directory. Exit status is 0 on success and 1
when a required base is unavailable.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

try:
    import git_base
except ImportError:  # imported as ``scripts.<module>``
    from scripts import git_base

ZERO_SHA = "0" * 40
DEFAULT_BRANCH_FALLBACK = "main"
OUTPUT_KEYS = ("merge_base", "exact_base")
# Git object IDs on GitHub are SHA-1 today; accept SHA-256 lengths too.
SHA_PATTERN = re.compile(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}")
# Conservative branch-name check before a name becomes a git revision.
BRANCH_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
# Release tags are v<major>.<minor>.<patch>.
RELEASE_TAG_PATTERN = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")


@dataclass(frozen=True)
class Selection:
    """The comparison bases the check script should use."""

    merge_base: str = ""
    exact_base: str = ""

    def as_output(self) -> str:
        """Return the value in ``$GITHUB_OUTPUT`` format."""
        return "".join(f"{key}={getattr(self, key)}\n" for key in OUTPUT_KEYS)


class SelectionError(Exception):
    """A required comparison base is unavailable."""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=False,
    )


def _resolves(repo: Path, revision: str) -> bool:
    return _git(repo, "cat-file", "-e", f"{revision}^{{commit}}").returncode == 0


def _require_sha(label: str, value: str) -> str:
    """Return *value* when it is a commit object ID, else raise."""
    if not SHA_PATTERN.fullmatch(value):
        raise SelectionError(f"{label} must be a commit SHA: {value!r}")
    return value


def _require_branch(value: str) -> str:
    """Return *value* when it is a safe branch name, else raise."""
    if not BRANCH_PATTERN.fullmatch(value) or ".." in value:
        raise SelectionError(f"DEFAULT_BRANCH is not a valid branch name: {value!r}")
    return value


def escape_command_text(text: str) -> str:
    """Escape annotation text per the GitHub Actions workflow-command rules."""
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _exact_previous_tip(repo: Path, before: str) -> Selection:
    """Return the previous default-branch tip, fetching it when possible."""
    before = _require_sha("PUSH_BEFORE_SHA", before)
    if not _resolves(repo, before):
        _git(repo, "fetch", "--no-tags", "--depth=1", "origin", before)
    if not _resolves(repo, before):
        raise SelectionError(
            f"previous default-branch commit {before} is unavailable; "
            "approved text cannot be verified"
        )
    return Selection(exact_base=before)


def _reject_self_comparison(repo: Path, selection: Selection, label: str) -> Selection:
    """Return *selection*, else fail closed when it names ``HEAD``.

    Delegates to ``git_base.reject_self_comparison`` (shared with
    ``scripts/check_baseline_ratchet.py``, ``scripts/check_spec_validator.py``,
    and ``ci/run.py``) so every merge gate check reports the same
    diagnostic for a self-comparison. This script always runs in a CI
    workflow step, so it always passes ``is_ci=True``.
    """
    selected = selection.exact_base or selection.merge_base
    try:
        git_base.reject_self_comparison(repo, selected, is_ci=True, label=label)
    except git_base.SelfComparisonError as error:
        raise SelectionError(str(error)) from error
    return selection


def _is_merge_commit(repo: Path) -> bool:
    """Return True when ``HEAD`` has a second parent."""
    return _git(repo, "rev-parse", "--verify", "--quiet", "HEAD^2").returncode == 0


def _first_parent(repo: Path) -> str:
    """Return the first parent of ``HEAD``, else raise ``SelectionError``."""
    result = _git(repo, "rev-parse", "--verify", "HEAD^1")
    sha = result.stdout.strip()
    if result.returncode != 0 or not SHA_PATTERN.fullmatch(sha):
        raise SelectionError(
            "HEAD is a merge commit but its first parent does not resolve to a commit"
        )
    return sha


def _merge_base(repo: Path, label: str, base: str) -> Selection:
    """Validate *base* and return its merge base with ``HEAD``."""
    base = _require_sha(label, base)
    if not _resolves(repo, base):
        raise SelectionError(f"{label} {base} is not present in this checkout")
    result = _git(repo, "merge-base", base, "HEAD")
    if result.returncode != 0:
        detail = result.stderr.strip()
        raise SelectionError(f"git merge-base {base} HEAD failed for {label}: {detail}")
    merge_base = result.stdout.strip()
    if not merge_base:
        raise SelectionError(
            f"git merge-base found no common ancestor for {label} {base} and HEAD"
        )
    return Selection(merge_base=merge_base)


def _list_release_tags(repo: Path) -> list[str]:
    """Return the local release tags, highest version first."""
    result = _git(repo, "tag", "--list", "v[0-9]*", "--sort=-v:refname")
    if result.returncode != 0:
        detail = result.stderr.strip()
        raise SelectionError(f"git tag --list failed: {detail}")
    return [
        line.strip()
        for line in result.stdout.splitlines()
        if RELEASE_TAG_PATTERN.fullmatch(line.strip())
    ]


def _tag_commit(repo: Path, tag: str) -> str:
    """Return the commit *tag* resolves to, else raise ``SelectionError``."""
    result = _git(repo, "rev-parse", f"{tag}^{{commit}}")
    sha = result.stdout.strip()
    if result.returncode != 0 or not SHA_PATTERN.fullmatch(sha):
        raise SelectionError(
            f"release tag {tag} does not resolve to a commit; "
            "the previous tag cannot be resolved"
        )
    return sha


def _bootstrap_base(repo: Path, default_branch: str) -> Selection:
    """Return the default-branch bootstrap base for a tag without a predecessor."""
    ref = f"origin/{default_branch}"
    if not _resolves(repo, ref):
        raise SelectionError(
            f"{ref} is not present in this checkout; "
            "the release tag has no comparison base"
        )
    if git_base.is_ancestor(repo, "HEAD", ref):
        result = _git(repo, "rev-parse", "HEAD^1")
        base = result.stdout.strip()
        if result.returncode != 0 or not SHA_PATTERN.fullmatch(base):
            raise SelectionError(
                f"HEAD is the root commit; {ref} has no previous "
                "default-branch tip to compare against"
            )
        return Selection(exact_base=base, merge_base=base)
    result = _git(repo, "merge-base", "HEAD", ref)
    base = result.stdout.strip()
    if result.returncode != 0:
        detail = result.stderr.strip()
        raise SelectionError(f"git merge-base HEAD {ref} failed: {detail}")
    if not base:
        raise SelectionError(
            f"git merge-base found no common ancestor for HEAD and {ref}"
        )
    return Selection(exact_base=base, merge_base=base)


def _tag_push_selection(repo: Path, ref: str, default_branch: str) -> Selection:
    """Return the comparison base for a push to a tag ref."""
    current_tag = ref[len("refs/tags/") :]
    if not RELEASE_TAG_PATTERN.fullmatch(current_tag):
        return _bootstrap_base(repo, default_branch)
    tags = _list_release_tags(repo)
    if not tags:
        # No local release tags at all; one fetch attempt, then re-list.
        # A fetch failure is not itself an error.
        _git(repo, "fetch", "--tags", "--force", "origin")
        tags = _list_release_tags(repo)
    candidates = [tag for tag in tags if tag != current_tag]
    for tag in candidates:
        commit = _tag_commit(repo, tag)
        if git_base.is_ancestor(repo, commit, "HEAD"):
            return Selection(exact_base=commit, merge_base=commit)
    if candidates:
        raise SelectionError(
            "release tags exist but none is an ancestor of HEAD: "
            + ", ".join(candidates)
        )
    return _bootstrap_base(repo, default_branch)


def _require_event_base(environ: dict[str, str], label: str, event: str) -> str:
    """Return the event base for *label*, else fail closed naming the input."""
    base = environ.get(label, "").strip()
    if not base:
        raise SelectionError(f"{label} is required for a {event} event")
    return base


def select(environ: dict[str, str], repo: Path) -> Selection:
    """Map event fields to a comparison-base selection.

    Raises ``SelectionError`` when a base that the event requires cannot be
    resolved, so the caller fails instead of comparing a tree with itself.
    """
    default_branch = _require_branch(
        environ.get("DEFAULT_BRANCH", "").strip() or DEFAULT_BRANCH_FALLBACK
    )
    event = environ.get("GITHUB_EVENT_NAME", "").strip()
    if not event:
        raise SelectionError(
            "GITHUB_EVENT_NAME is required; no event base can be selected"
        )

    if event == "pull_request":
        base = _require_event_base(environ, "PULL_REQUEST_BASE_SHA", event)
        base = _require_sha("PULL_REQUEST_BASE_SHA", base)
        if not _resolves(repo, base):
            raise SelectionError(
                f"PULL_REQUEST_BASE_SHA {base} is not present in this checkout"
            )
        if _is_merge_commit(repo):
            # A synthetic pull request merge commit has the base branch
            # tip as its first parent. Selecting it makes the downstream
            # diff cover the pull request changes alone, without changes
            # that landed on the base branch after the pull request
            # forked. Do not trust the merge-commit shape alone: the
            # event base must be an ancestor of (or equal to) that
            # first parent, else fail closed instead of selecting a
            # base the pull request branch cannot account for.
            first_parent = _first_parent(repo)
            if not git_base.is_ancestor(repo, base, first_parent):
                raise SelectionError(
                    f"PULL_REQUEST_BASE_SHA {base} is not an ancestor of "
                    f"the first parent of HEAD ({first_parent}); "
                    "refusing to isolate the pull request diff"
                )
            selection = Selection(merge_base=first_parent)
            return _reject_self_comparison(repo, selection, "PULL_REQUEST_BASE_SHA")
        selection = _merge_base(repo, "PULL_REQUEST_BASE_SHA", base)
        return _reject_self_comparison(repo, selection, "PULL_REQUEST_BASE_SHA")
    if event == "merge_group":
        base = _require_event_base(environ, "MERGE_GROUP_BASE_SHA", event)
        selection = _merge_base(repo, "MERGE_GROUP_BASE_SHA", base)
        return _reject_self_comparison(repo, selection, "MERGE_GROUP_BASE_SHA")
    if event == "workflow_dispatch":
        base = _require_event_base(environ, "WORKFLOW_DISPATCH_BASE_SHA", event)
        selection = _merge_base(repo, "WORKFLOW_DISPATCH_BASE_SHA", base)
        return _reject_self_comparison(repo, selection, "WORKFLOW_DISPATCH_BASE_SHA")
    if event == "push":
        ref = environ.get("GITHUB_REF", "").strip()
        before = environ.get("PUSH_BEFORE_SHA", "").strip()
        if ref.startswith("refs/tags/"):
            selection = _tag_push_selection(repo, ref, default_branch)
            return _reject_self_comparison(repo, selection, ref)
        if not before or before == ZERO_SHA:
            raise SelectionError(
                "PUSH_BEFORE_SHA is required for a push event "
                "and must not be the zero SHA"
            )
        if ref == f"refs/heads/{default_branch}":
            return _reject_self_comparison(
                repo, _exact_previous_tip(repo, before), "PUSH_BEFORE_SHA"
            )
        selection = _merge_base(repo, "PUSH_BEFORE_SHA", before)
        return _reject_self_comparison(repo, selection, "PUSH_BEFORE_SHA")
    raise SelectionError(
        f"GITHUB_EVENT_NAME {event!r} is not supported; "
        "expected pull_request, merge_group, push, or workflow_dispatch"
    )


def main(argv: Sequence[str] | None = None) -> int:
    """Write the selected bases and return an exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        selection = select(dict(os.environ), Path.cwd())
    except SelectionError as error:
        print(f"::error::{escape_command_text(str(error))}", file=sys.stderr)
        return 1
    output = selection.as_output()
    destination = os.environ.get("GITHUB_OUTPUT", "").strip()
    if destination:
        with open(destination, "a", encoding="utf-8") as handle:
            handle.write(output)
    else:
        sys.stdout.write(output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
