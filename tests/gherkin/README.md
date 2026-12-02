# Gherkin test runner and `@req:<ID>` tag extraction

This module runs the Gherkin feature files that demonstrate ProtoBot
requirements and extracts their `@req:<ID>` associations and recorded
execution status, as described in
[`docs/architecture/ProtoBotV2.md`][protobotv2] ("Tests and requirement
evidence report", Appendix B). (ADR-0004 records V2 adoption and Open
Question 1.) CI runs the shared Go module checks for this module:
`gofmt`, `golangci-lint`, `go vet`, and unit tests.
`scripts/discover_go_modules.py` discovers every Go module in the tree
except the `tests/lint/fixtures` test data, and the `go-module-checks`
matrix job in `.github/workflows/ci-workflow.yaml` runs those checks for
each one. A new module needs no edit to that workflow file for the shared
checks (issue #628). The CI `evidence` job invokes the runner through
`scripts/generate_evidence_report.py`; thinner workflow task separation
remains issue #380.

[protobotv2]: ../../docs/architecture/ProtoBotV2.md

## Feature tagging conventions

- Exactly one requirement per `.feature` file. Under the Gherkin MVP, a
  Feature carries exactly one `@req:<ID>` tag on the line (or lines)
  immediately above the `Feature:` keyword — the **Feature-level** tag block.
  A feature file carrying more than one `@req` tag is rejected as an error.
  A tag on a `Scenario:`, `Scenario Outline:`, or `Examples:` line is not a
  Feature-level association and extraction ignores it.
- Non-Gherkin internal unit tests may remain untagged; they run as ordinary
  derived implementation code and this module does not scan them. The
  structural reference check that `@req:<ID>` tags resolve to known
  requirement IDs lives in `validator/internal/testtags`, not here; this
  module's extraction is deliberately independent of that check so swapping
  the Gherkin runner later does not change how a tag is read.
- Malformed `@req:` tags (such as `@req:` with an empty ID) are intentionally
  ignored during extraction rather than treated as fatal errors; structural
  validation of requirement tags is the responsibility of
  `validator/internal/testtags`.
- A tag referencing a retired requirement ID is valid historical evidence; it
  is still extracted and reported like any other association. Whether it
  satisfies an _active_ requirement is an evidence-report concern, not an
  extraction concern.

See [`features/cli_validate.feature`](features/cli_validate.feature) for a
worked example tagged `@req:REQ-CLI-00001`.

Note on REQ-CLI-00001 scope: `REQ-CLI-00001` specifies validating both
registered artifacts and structured records. The scenario in
`features/cli_validate.feature` exercises the `validator` binary against
structured records on a clean checkout; the current V2 validator does
not cover the registered-artifact clause (retiring the legacy V1 CLI
requirement records is tracked in issue #417).

## Runner commands

Run the tagged feature files under `features/` and print a pretty-formatted
result:

```sh
cd tests/gherkin
GOWORK=off go run ./cmd/run-features
```

Record per-scenario execution status as a Cucumber JSON report for the
extraction tool to consume:

```sh
cd tests/gherkin
GOWORK=off go run ./cmd/run-features --report /tmp/gherkin-report.json
```

`--features <dir-or-file>` selects which feature file(s) to run (default
`features`) and `--tags <expression>` filters scenarios by godog's Cucumber
tag-expression syntax (for example `--tags "@req:REQ-CLI-00001"`).
`GOWORK=off go test ./...` also runs the unit tests for the tag extraction
and association package (`internal/reqtags/reqtags_test.go`), but does not
execute the `.feature` files themselves — that is `cmd/run-features`'s job.

`GOWORK=off` keeps this module's dependency resolution scoped to its own
`go.mod`, matching the other local Go tool invocations in
`scripts/check_govet.py` and `scripts/check_spec_validator.py`.

## Extracting requirement associations

Build the deterministic requirement-association report from the feature
files alone (every association reports `"status": "missing"`, since no test
has run):

```sh
cd tests/gherkin
GOWORK=off go run ./cmd/extract-req-tags
```

Join that structural extraction with a runner's recorded execution status:

```sh
cd tests/gherkin
GOWORK=off go run ./cmd/run-features --report /tmp/gherkin-report.json
GOWORK=off go run ./cmd/extract-req-tags --report /tmp/gherkin-report.json
```

The output is a JSON array of associations sorted by requirement ID, then
feature URI, then scenario name, with one entry per `(requirement ID,
collected scenario)` pair:

```json
[
  {
    "requirement_id": "REQ-CLI-00001",
    "feature": "Specification check validates registered artifacts",
    "uri": "features/cli_validate.feature",
    "scenario": "Validator accepts a conforming checkout",
    "status": "passed"
  }
]
```

`status` is one of godog's step statuses (`passed`, `failed`, `ambiguous`,
`undefined`, `pending`, `skipped`) taken from the scenario's least favorable
step, or `missing` when no report entry exists for the feature's URI — the
"untested implementation gap" case from `ProtoBotV2.md`.

`cmd/run-features` executes feature files and writes the Cucumber JSON
report, while `cmd/extract-req-tags` walks feature files, parses Cucumber
JSON, and joins associations deterministically: sorted file traversal,
de-duplicated tag IDs, and a stable sort (`sort.SliceStable`) on the combined
output, so re-running against the same inputs reproduces the same JSON
byte-for-byte.

This report is the extraction half described in `ProtoBotV2.md`. The
per-ID evidence report at an exact commit SHA joins it with the active
requirement records.

### Known limitations

- `status: "missing"` currently conflates a feature with no test execution
  report with one that ran but produced no scenarios for its URI. The
  evidence generator distinguishes a missing report (incomplete collection)
  from a missing association: a requirement with only missing associations is
  `untested`, while missing associations mixed with collected results make it
  `incomplete`. The extraction report alone does not make that distinction.
- Requirement joins operate at feature-URI granularity. Scenarios filtered
  out by `--tags` do not appear in the execution report and are omitted from
  the associations rather than reported as missing.
- Scenario Outline example rows share the outline's scenario name, so their
  evidence entries are not individually distinguishable.

## Python wrapper script

`scripts/run_gherkin_tests.py` wraps both Go commands for convenience:

```sh
python3 scripts/run_gherkin_tests.py [--features <path>] [--out <path>]
```

It runs the suite, writes a temporary execution report, runs tag extraction
against that report, writes the deterministic requirement-association JSON
to stdout (or `--out`), and propagates the test runner's exit code.

## Per-ID evidence report

`scripts/generate_evidence_report.py` joins the association report with the
active records under `spec/requirements/` and writes one report for the exact
`HEAD` commit. The checkout must be clean: tracked or untracked changes would
otherwise attribute working-tree results to the committed SHA, so the
generator reports an incomplete collection instead of running the suite.

```sh
python3 scripts/generate_evidence_report.py \
  [--features <path>] [--repo-root <path>] [--out <path>]
```

The default output is `evidence-report.json` at the repository root; it is
derived CI output and not committed. The report records the commit SHA, the
collection status, a summary, and one entry per active requirement. Each
requirement status is `passing`, `failing`, `skipped`, `untested`, or
`incomplete`, with the associated collected scenario results beneath it.
Retired requirements and tests tagged only to retired or unknown IDs do not
satisfy an active requirement.

When a requirement has both failed and missing associations, `failing` takes
precedence over `missing`. Otherwise a requirement with only missing
associations is `untested`, and missing associations mixed with collected
non-failing results make it `incomplete`. A requirement cannot be `passing`
unless every associated scenario collected from the selected `--features`
input was collected and passed. Features excluded by that selection are
outside the report's passing guarantee.

Collection is `complete` when a valid association report is produced, even
when the test runner exits non-zero for failing scenarios. A missing or
malformed association report, an unreadable requirement record, or a failure
to read the exact commit SHA makes the report `incomplete`; every listed
requirement is then also `incomplete`. Incomplete evidence never counts as
passing. An association with an execution status but no scenario is malformed
and makes collection `incomplete`; only the producer's `status: "missing"`
placeholder may omit the scenario.

The CI `evidence` job generates the report and uploads it as an artifact on
every run, including when tests fail. The upload uses `if: always()` so a
missing artifact itself remains detectable as incomplete evidence.

## Module layout

- `features/` — tagged `.feature` files, one requirement per file.
- `internal/steps/` — godog step definitions shared by the feature files.
- `internal/reqtags/` — tag extraction, Cucumber JSON report parsing, and
  the deterministic association join.
- `cmd/run-features/` — the Gherkin test runner (wraps `godog.TestSuite`).
- `cmd/extract-req-tags/` — the extraction script (wraps `internal/reqtags`).
