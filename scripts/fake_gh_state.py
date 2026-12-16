#!/usr/bin/env python3
"""Generic endpoint-table ``gh`` fake for stateful test suites (issue #1022).

``scripts/fake_gh.py`` centralized the ``FAKE_GH_DIR``-fixture stub
shared by ``test_conflict_router.py``, ``test_conflict_dispatch_workflow.py``,
and ``test_pre_conflict_fix.py``. Several other suites embed a
*different* shape of ``gh`` stub: instead of serving fixed JSON files
from a directory, they build the response for each call from
suite-specific environment variables, and some need a call to serve a
different answer depending on how many times a related endpoint has
already been invoked (e.g. a run transitioning from ``queued`` to
``in_progress`` between two polls). Folding that directly into
``fake_gh.py``'s fixture-directory model would require either growing
its shell case statement per consumer or forcing every consumer onto
the single-fixture-directory contract.

This module provides the reusable pieces those suites need instead: an
ordered table of ``(invocation pattern -> response)`` rules, a
per-rule failure flag, and two sequencing primitives (a private
per-rule response list, and a named counter shared across rules so
unrelated endpoints can see a common call count). The fake itself is a
small Python script (no ``bash``/``jq`` dependency) driven entirely by
a JSON table the caller writes; consumers keep using plain keyword
arguments at the call site and never touch the table format directly.
``FAKE_GH_STATE_DIR`` must not be shared across concurrently-running
fake gh invocations; each independent invocation chain requires its
own dedicated state directory. Matching treats ``*`` as the only
wildcard; literal ``*`` cannot be matched as literal text because no
``gh`` CLI invocation line requires matching a literal asterisk in
arguments.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# The fake's whole behavior is data-driven: it reads FAKE_GH_ENDPOINTS
# (a JSON array of rule objects, see EndpointTable.add) and matches the
# space-joined argument vector against each rule's `match` glob in
# order, mirroring the ad hoc `case "$*" in ...` matching the suites
# being migrated used before extraction. FAKE_GH_STATE_DIR holds the
# per-invocation-chain counters and the fail-once marker; callers must
# give each independent fake-gh invocation chain (one per subprocess
# run under test) its own, fresh state directory. FAKE_GH_STATE_DIR must
# not be shared across concurrently-running fake gh invocations.
SCRIPT = r"""#!/usr/bin/env python3
import json
import os
import re
import sys
from pathlib import Path


def _match(pattern: str, line: str) -> bool:
    # A minimal glob: "*" matches any run of characters, every other
    # character (including jq-expression punctuation like "[", "]",
    # "?", and "|") is matched literally. fnmatch.fnmatch treats "?"
    # and "[seq]" as wildcards too, which misfires on the jq filter
    # expressions these invocation lines embed verbatim. Literal "*"
    # cannot be matched as literal text because "*" is always treated
    # as a wildcard.
    regex = "^" + "(?:.*)".join(re.escape(part) for part in pattern.split("*")) + "$"
    return re.match(regex, line, re.DOTALL) is not None


def _consume_sequence(state_dir: Path, key: str, values: list) -> str:
    counter_path = state_dir / f"{key}.count"
    try:
        count = int(counter_path.read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        count = 0
    value = values[min(count, len(values) - 1)]
    counter_path.write_text(str(count + 1), encoding="utf-8")
    return value


def _group_count(state_dir: Path, group: str) -> int:
    counter_path = state_dir / f"group-{group}.count"
    try:
        count = int(counter_path.read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        count = 0
    count += 1
    counter_path.write_text(str(count), encoding="utf-8")
    return count


def main() -> int:
    line = " ".join(sys.argv[1:])

    log_path = os.environ.get("FAKE_GH_LOG")
    if log_path:
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    if os.environ.get("FAKE_GH_FAIL"):
        print("fake gh: forced failure", file=sys.stderr)
        return 1

    state_dir_env = os.environ.get("FAKE_GH_STATE_DIR")
    if not state_dir_env:
        print("fake gh: FAKE_GH_STATE_DIR must be set", file=sys.stderr)
        return 1

    state_dir = Path(state_dir_env)
    state_dir.mkdir(parents=True, exist_ok=True)

    if os.environ.get("FAKE_GH_FAIL_ONCE"):
        marker = state_dir / "fail-once.consumed"
        try:
            marker.touch(exist_ok=False)
        except FileExistsError:
            pass
        else:
            print("fake gh: forced failure (once)", file=sys.stderr)
            return 1

    endpoints_path = os.environ.get("FAKE_GH_ENDPOINTS")
    rules = json.loads(Path(endpoints_path).read_text(encoding="utf-8")) if endpoints_path else []

    for index, rule in enumerate(rules):
        if not _match(rule["match"], line):
            continue
        fail_env = rule.get("fail_env")
        if fail_env and os.environ.get(fail_env):
            print(rule.get("fail_message", "fake gh: forced failure"), file=sys.stderr)
            return 1
        responses = rule.get("responses")
        group = rule.get("counter_group")
        if responses is not None:
            value = _consume_sequence(state_dir, f"rule-{index}", responses)
        elif group is not None:
            count = _group_count(state_dir, group)
            overrides = rule.get("overrides", {})
            value = overrides.get(str(count), rule.get("response", ""))
        else:
            value = rule.get("response", "")
        sys.stdout.write(value)
        return 0

    print(f"fake gh: unhandled invocation: {line}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
"""


def write(bin_dir: Path, *, name: str = "gh") -> Path:
    """Write the endpoint-table fake ``gh`` script into *bin_dir*.

    Returns the path to the written file, executable. The caller must
    put *bin_dir* on ``PATH`` and ``python3`` must be resolvable from
    it (the script's own shebang is ``#!/usr/bin/env python3``, so the
    real interpreter just needs to be reachable, e.g. via a symlink
    from ``host_tool.require_host_binary("python3")``).
    """
    path = bin_dir / name
    path.write_text(SCRIPT, encoding="utf-8")
    path.chmod(0o755)
    return path


class EndpointTable:
    """Builds the ordered rule list consumed by the fake ``gh`` script.

    Rules are matched in the order added, first match wins, mirroring
    the shell ``case`` statements this module replaces. A rule serves
    exactly one of: a single static ``response``; a private
    ``responses`` sequence (served in order, repeating the last entry
    once exhausted); or a ``response`` with per-count ``overrides``
    keyed to a named, cross-rule ``counter_group`` (so two unrelated
    endpoints can share one call counter, e.g. a run that is reported
    ``queued`` on the first poll across either endpoint and
    ``in_progress`` on the second).
    """

    def __init__(self) -> None:
        self._rules: list[dict[str, Any]] = []

    @staticmethod
    def _validate(
        responses: list[str] | None,
        counter_group: str | None,
        overrides: dict[str, str] | None,
    ) -> None:
        if responses is not None and counter_group is not None:
            raise ValueError("responses and counter_group are mutually exclusive")
        if overrides and counter_group is None:
            raise ValueError("overrides requires counter_group")
        if responses is not None and len(responses) == 0:
            raise ValueError("responses must not be empty")

    def add(
        self,
        match: str,
        *,
        response: str = "",
        responses: list[str] | None = None,
        counter_group: str | None = None,
        overrides: dict[str, str] | None = None,
        fail_env: str | None = None,
        fail_message: str | None = None,
    ) -> None:
        self._validate(responses, counter_group, overrides)
        rule: dict[str, Any] = {"match": match}
        if responses is not None:
            rule["responses"] = list(responses)
        else:
            rule["response"] = response
            if counter_group is not None:
                rule["counter_group"] = counter_group
                rule["overrides"] = dict(overrides or {})
        if fail_env:
            rule["fail_env"] = fail_env
        if fail_message:
            rule["fail_message"] = fail_message
        self._rules.append(rule)

    def write(self, path: Path) -> Path:
        path.write_text(json.dumps(self._rules), encoding="utf-8")
        return path
