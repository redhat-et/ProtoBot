#!/usr/bin/env python3
"""Evaluate the ``ci-success`` aggregate gate.

The ``ci-success`` job checks out a trusted revision of ``ci/`` (the
comparison base, or the default-branch copy), and the ``aggregate`` task
in ``ci/Makefile`` runs this module from that trusted checkout. It
reads the job results, the selected check profile, and the workflow ref
from the environment. A pull request therefore cannot change the
aggregate logic that judges it; the workflow definition itself remains
human-reviewed.

The trusted checkout's ``ALL_JOBS`` is authoritative. A job present in
``NEEDS_JSON`` that is not in ``ALL_JOBS`` is an unrecognized member.
The aggregate accepts an unrecognized member only when its ``result``
is ``success``, or ``skipped`` when the current ``expected_skips(...)``
set is non-empty. A failed, cancelled, or otherwise non-success
unrecognized member fails the aggregate. A member named in ``ALL_JOBS``
but missing from ``NEEDS_JSON`` stays a hard ``AggregateError``. This
lets a pull request add a job to the ``needs`` list and to ``ALL_JOBS``
in one diff without fail-open: the base evaluator requires the newcomer
to report ``success`` or a permitted skip, and the next base revision
knows it.

The specification profile skips the implementation-only jobs. The
aggregate accepts those skips and still rejects a failed, cancelled, or
unexpectedly skipped job. A default-branch run, and an implementation
profile, require every job.

A tag push runs the comparison-based gate: ``pre-commit`` and
``validator`` must succeed, ``split-gate`` skips (a release-to-release
diff is mixed by construction), and the implementation-only jobs must
run. A new non-default branch push has no previous tip. The
``pre-commit``, ``validator``, and ``split-gate`` jobs skip on that
event. The aggregate accepts those skips. A failed gate job
still fails. A skipped or failed build or evidence job still fails. An
empty profile is valid on those events.

``NEEDS_JSON`` is the JSON object from ``${{ toJSON(needs) }}``. Each
job entry carries a ``result`` field.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping

ZERO_SHA = "0" * 40
GATE_JOBS = (
    "pre-commit",
    "validator",
    "split-gate",
)
ALWAYS_REQUIRED = GATE_JOBS + (
    "gate-rehearsal",
    "scm",
    "wms",
)
IMPLEMENTATION_ONLY = (
    "discover-go-modules",
    "go-module-checks",
    "evidence",
)
ALL_JOBS = ALWAYS_REQUIRED + IMPLEMENTATION_ONLY


class AggregateError(Exception):
    """The aggregate inputs are incomplete or inconsistent."""


def parse_needs(raw: str) -> tuple[dict[str, str], dict[str, str]]:
    """Return recognized and unrecognized job results.

    The first mapping holds the results for the jobs in ``ALL_JOBS``.
    The second holds the results for any other jobs in ``NEEDS_JSON``,
    keyed by job name. Raise ``AggregateError`` on incomplete or
    inconsistent input.
    """
    if not raw.strip():
        raise AggregateError("NEEDS_JSON is required")
    try:
        document = json.loads(raw)
    except json.JSONDecodeError as error:
        raise AggregateError(f"NEEDS_JSON is not valid JSON: {error}") from error
    if not isinstance(document, dict):
        raise AggregateError("NEEDS_JSON must be a JSON object")
    for job, entry in document.items():
        if not isinstance(entry, dict):
            raise AggregateError(f"job {job!r} in NEEDS_JSON is not an object")
        result = entry.get("result")
        if not isinstance(result, str):
            raise AggregateError(f"job {job!r} has no result")
    results: dict[str, str] = {}
    for job in ALL_JOBS:
        entry = document.get(job)
        if entry is None:
            raise AggregateError(f"required job {job!r} is missing from NEEDS_JSON")
        results[job] = entry["result"]
    unrecognized = {
        job: entry["result"] for job, entry in document.items() if job not in ALL_JOBS
    }
    return results, unrecognized


def expected_skips(
    profile: str,
    ref: str,
    default_branch: str,
    event: str = "",
    before: str = "",
) -> set[str]:
    """Return the jobs this run may skip, or raise ``AggregateError``."""
    new_branch_push = (
        before == ZERO_SHA
        and bool(default_branch)
        and ref != f"refs/heads/{default_branch}"
    )
    if event == "push" and ref.startswith("refs/tags/"):
        return {"split-gate"}
    if event == "push" and new_branch_push:
        return set(GATE_JOBS)
    if default_branch and ref == f"refs/heads/{default_branch}":
        return set()
    if profile == "implementation":
        return set()
    if profile == "specification":
        return set(IMPLEMENTATION_ONLY)
    raise AggregateError(f"unknown or missing check profile: {profile!r}")


def evaluate(
    environ: Mapping[str, str] | None = None,
    stdout=None,
) -> int:
    """Evaluate the aggregate gate and return 0 or 1."""
    env = os.environ if environ is None else environ
    out = sys.stdout if stdout is None else stdout
    results, unrecognized = parse_needs(env.get("NEEDS_JSON", ""))
    profile = env.get("PROFILE", "").strip()
    ref = env.get("REF", "").strip()
    default_branch = env.get("DEFAULT_BRANCH", "").strip()
    event = env.get("EVENT_NAME", "").strip()
    before = env.get("BEFORE", "").strip()
    skips = expected_skips(profile, ref, default_branch, event, before)

    failures: list[str] = []
    for job in ALL_JOBS:
        result = results[job]
        line = f"{job}: {result}"
        if result == "success":
            print(line, file=out)
            continue
        if result == "skipped" and job in skips:
            print(f"{line} (expected)", file=out)
            continue
        print(line, file=out)
        failures.append(f"{job} was {result}")

    for job in sorted(unrecognized):
        result = unrecognized[job]
        line = f"{job}: {result} (not in trusted membership)"
        if result == "success":
            print(line, file=out)
            continue
        if result == "skipped" and skips:
            print(
                f"{job}: skipped (not in trusted membership; skip permitted)", file=out
            )
            continue
        print(line, file=out)
        failures.append(f"{job} was {result} (not in trusted membership)")

    if failures:
        print("::error::" + "; ".join(failures), file=out)
        return 1
    print("ALL REQUIRED JOBS PASSED", file=out)
    return 0
