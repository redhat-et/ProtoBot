#!/usr/bin/env python3
"""Per-endpoint file-map mode for the shared fake ``gh`` CLI (issue #1226).

``scripts/test_pre_protobot_coordinator.py`` embedded its own ``FAKE_GH``
stub (issue #367): a dozen-plus GitHub API endpoints, each served from a
fixture file named by its own ``FAKE_GH_<NAME>_FILE`` environment
variable -- a scheme distinct from ``scripts/fake_gh.py``'s canonical
``FAKE_GH_DIR``/``<name>.json`` convention, because this suite's harness
digest and snapshot flows exercise far more distinct endpoints than any
other consumer, each needing its own fixture. Per the maintainer design
decisions on #1022 (comment 7747367254, decision #3), this module
extends the shared helper with that scheme as a reusable **file-map
mode**, instead of leaving the dispatch logic duplicated inside the test
file: a caller supplies a declarative table of
``(path pattern, file-env-var name, empty_fails)`` rows instead of
hand-writing a bash ``case`` arm per endpoint.

``write(bin_dir, table, extra_cases=...)`` builds the fake and installs
it into *bin_dir*, mirroring ``scripts/fake_gh.py``'s ``write()``. Reuses
``scripts/fake_gh.py``'s ``GENERIC_PRIMITIVES`` (``sequence_value_file``,
``maybe_fail``) rather than duplicating them.

Table-driven dispatch (``gh api`` ``GET`` only; every row is tried in
order, the first matching ``case`` pattern wins, exactly like a
hand-written ``case`` statement would):

``pattern``
    A bash ``case`` glob matched against the request path (the first
    non-flag argument after ``api``), e.g. ``repos/*/issues/[0-9]*``.
    Escape a literal ``?`` in a query-string pattern as ``\\?`` the same
    way a hand-written ``case`` arm would.
``file_env``
    The name (not the value) of the environment variable naming the
    fixture file to serve, e.g. ``FAKE_GH_STATUS_ISSUE_FILE``. Resolved
    at request time via bash indirect expansion (``${!file_env}``), so
    each endpoint keeps reading the file named by its own env var -- the
    stub's existing scheme, preserved verbatim by this migration.
``empty_fails``
    When true, a missing or empty fixture file fails the call (exit 1,
    no message -- matching the original stub's ``gh api`` 404 emulation
    for link-lookup endpoints, whose callers already redirect stderr).
    When false, a missing fixture fails the same way ``cat`` on a
    missing file would (uncaught, via ``set -e``) -- the original
    stub's behavior for every other endpoint, none of which modeled a
    graceful 404.

A matched fixture file is served two ways, mirroring the canonical
``sequence_value`` contract in ``scripts/fake_gh.py``: a file that
parses as a JSON array is walked one element per call via
``sequence_value_file`` (so a rotating sequence -- e.g. the
``FAKE_GH_MAIN_SHA_LIST`` convention the post-script suite's embedded
stub uses, issue #1227 -- is expressible as a plain array fixture
through the same shared primitive canonical ``FAKE_GH_DIR`` consumers
use); anything else (an object, a scalar, concatenated JSON lines such
as a ``--jq '.[]'`` stream fixture, or non-JSON content such as a zip
archive) is served verbatim via ``cat``.

``extra_cases`` is literal bash ``case`` arm text (pattern/body/``;;``
blocks) spliced into a second dispatch the table cannot express --
either because the response is computed (filtered, paginated, gated by
several independent fixtures) rather than served from one file, or
because it answers a non-``GET`` method. It runs after every table row
has been tried and missed, in the same order it is given. A
``field_value NAME`` helper is available to it: it reads the value of
the most recent ``-f``/``-F``/``--field``/``--raw-field NAME=value``
argument the call passed (e.g. ``search/issues``'s ``q=`` and ``page=``
fields), printing nothing and returning 1 if the field was not given.

Every invocation is logged to ``FAKE_GH_LOG`` (one line per call, the
raw argument vector) when that variable is set, exactly like
``scripts/fake_gh.py``. A ``-f``/``-F``/``--field``/``--raw-field``
argument whose value is a ``key=@file`` reference additionally logs the
named file's content, delimited by ``--- file: <path> ---`` /
``--- end file ---`` markers -- generalized from the post-script
suite's embedded stub (issue #1227) so a future POST-field consumer of
this module does not have to re-derive it.

``FAKE_GH_FAIL=1`` forces every command to fail before it is parsed,
matching ``scripts/fake_gh.py``.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

if __package__:
    from scripts.fake_gh import GENERIC_PRIMITIVES
else:
    from fake_gh import GENERIC_PRIMITIVES


class FileMapEntry(NamedTuple):
    """One file-map dispatch row. See the module docstring for the contract."""

    pattern: str
    file_env: str
    empty_fails: bool = False


_PREFIX = r"""#!/usr/bin/env bash
set -euo pipefail

# Logs every invocation (and the content of any `key=@file` field) to
# FAKE_GH_LOG so a test can assert on what was sent without racing the
# real script's own temp-file cleanup (issue #1226).
if [ -n "${FAKE_GH_LOG:-}" ]; then
  {
    printf '%s\n' "$*"
    prev=""
    for arg in "$@"; do
      is_field=0
      case "${prev}" in
        -f|-F|--field|--raw-field)
          is_field=1
          ;;
      esac
      if [ "${is_field}" -eq 1 ]; then
        case "${arg}" in
          *=@*)
            file="${arg#*=@}"
            echo "--- file: ${file} ---"
            cat "${file}" 2>/dev/null || true
            echo "--- end file ---"
            ;;
        esac
      fi
      prev="${arg}"
    done
  } >> "${FAKE_GH_LOG}"
fi
if [ -n "${FAKE_GH_FAIL:-}" ]; then
  echo "fake gh: forced failure" >&2
  exit 1
fi
"""

_FIELD_PARSER = r"""
if [ "${1:-}" != "api" ]; then
  echo "fake gh: unsupported subcommand: ${1:-}" >&2
  exit 1
fi
shift
method="GET"
path=""
fields=()
while [ $# -gt 0 ]; do
  case "$1" in
    -X|--method)
      method="$2"
      shift 2
      ;;
    -f|--field|-F|--raw-field)
      fields+=("$2")
      shift 2
      ;;
    --jq)
      shift 2
      ;;
    --input)
      shift 2
      ;;
    --paginate|--slurp)
      shift
      ;;
    --*)
      shift
      ;;
    *)
      if [ -z "${path}" ]; then
        path="$1"
      fi
      shift
      ;;
  esac
done

# Reads the value of the most recent -f/-F/--field/--raw-field NAME=value
# argument the call passed; prints nothing and returns 1 if absent.
field_value() {
  local key="$1" entry i
  for ((i=${#fields[@]}-1; i>=0; i--)); do
    entry="${fields[i]}"
    case "${entry}" in
      "${key}="*)
        printf '%s' "${entry#*=}"
        return 0
        ;;
    esac
  done
  return 1
}
"""

_TABLE_DISPATCH = r"""
if [ "${method}" = "GET" ]; then
  while IFS=$'\t' read -r fm_pattern fm_file_env fm_empty_fails; do
    [ -z "${fm_pattern:-}" ] && continue
    case "${path}" in
      ${fm_pattern})
        fm_file="${!fm_file_env:-}"
        if [ "${fm_empty_fails}" = "1" ] && { [ -z "${fm_file}" ] || [ ! -s "${fm_file}" ]; }; then
          exit 1
        fi
        probe="raw"
        if [ -s "${fm_file}" ]; then
          probe=$(python3 -c '
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        value = json.load(fh)
except Exception:
    print("raw")
    sys.exit(0)
if value is None or value == "" or value == []:
    print("empty_array" if isinstance(value, list) else "empty_raw")
elif isinstance(value, list):
    print("array")
else:
    print("raw")
' "${fm_file}" 2>/dev/null || echo "raw")
        fi
        if [ "${fm_empty_fails}" = "1" ]; then
          case "${probe}" in
            empty_*)
              exit 1
              ;;
          esac
        fi
        case "${probe}" in
          array|empty_array)
            sequence_value_file "${fm_file}" "${fm_file}.index" ""
            ;;
          *)
            cat "${fm_file}"
            ;;
        esac
        exit 0
        ;;
    esac
  done <<< "${FAKE_GH_FILE_MAP_TABLE}"
fi

case "${path}" in
"""

_SUFFIX = r"""
  *)
    echo "fake gh: unhandled api path: ${path} (method=${method})" >&2
    exit 1
    ;;
esac
"""


def write(
    bin_dir: Path,
    table: Sequence[FileMapEntry],
    *,
    extra_cases: str = "",
    name: str = "gh",
) -> Path:
    """Write the file-map-mode fake ``gh`` script into *bin_dir*.

    *table* drives per-endpoint dispatch; see the module docstring for
    the row contract. *extra_cases* is literal bash ``case`` arm text
    for endpoints the table cannot express (computed/gated responses,
    non-``GET`` methods). Returns the path to the written file, which
    is made executable. The caller is responsible for putting
    *bin_dir* on ``PATH`` and symlinking the host tools the script
    shells out to (``bash``, ``python3``; ``jq`` only if *extra_cases*
    uses it).
    """
    rows = "\n".join(
        f"{entry.pattern}\t{entry.file_env}\t{'1' if entry.empty_fails else '0'}"
        for entry in table
    )
    table_assignment = f"FAKE_GH_FILE_MAP_TABLE='{rows}\n'\n"
    script = (
        _PREFIX
        + GENERIC_PRIMITIVES
        + _FIELD_PARSER
        + table_assignment
        + _TABLE_DISPATCH
        + extra_cases
        + _SUFFIX
    )
    path = bin_dir / name
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    return path
