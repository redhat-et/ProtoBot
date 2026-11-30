# Gherkin test runner and `@req:<ID>` tag extraction

This module runs the Gherkin feature files that demonstrate ProtoBot
requirements and extracts their `@req:<ID>` associations and recorded
execution status, as described in
[`docs/architecture/ProtoBotV2.md`][protobotv2] ("Tests and requirement
evidence report", Appendix B) and [ADR-0004][adr-0004]. It is local tooling:
no `.github/workflows/` file invokes it yet (see issues #379 and #380).

[protobotv2]: ../../docs/architecture/ProtoBotV2.md
[adr-0004]: ../../docs/decisions/0004-adopt-protobot-v2.md

## Feature tagging conventions

- One requirement per `.feature` file. The `@req:<ID>` tag sits on the line
  (or lines) immediately above the `Feature:` keyword — the **Feature-level**
  tag block. A tag on a `Scenario:`, `Scenario Outline:`, or `Examples:` line
  is not a Feature-level association and extraction ignores it.
- A feature file may carry more than one `@req:<ID>` tag at Feature level
  when a test demonstrates several requirements; extraction associates the
  feature (and each of its scenarios, once run) with every tagged ID.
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
  satisfies an _active_ requirement is an evidence-report concern (issue
  #379), not an extraction concern.

See [`features/cli_validate.feature`](features/cli_validate.feature) for a
worked example tagged `@req:REQ-CLI-00001`.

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
tag-expression syntax (for example `--tags "@req:REQ-CLI-00001"`). `go test
./...` also runs the unit tests for the tag extraction and association package
(`internal/reqtags/reqtags_test.go`), but does not execute the `.feature` files
themselves — that is `cmd/run-features`'s job.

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
"untested implementation gap" case from `ProtoBotV2.md`. Both commands walk
feature files and parse Cucumber JSON deterministically: sorted file
traversal, de-duplicated and sorted tag IDs, and a stable sort on the
combined output, so re-running against the same inputs reproduces the same
JSON byte-for-byte.

This report is the extraction half described in `ProtoBotV2.md`; building
the per-ID evidence report at an exact commit SHA from it is tracked in
issue #379.

## Module layout

- `features/` — tagged `.feature` files, one requirement per file.
- `internal/steps/` — godog step definitions shared by the feature files.
- `internal/reqtags/` — tag extraction, Cucumber JSON report parsing, and
  the deterministic association join.
- `cmd/run-features/` — the Gherkin test runner (wraps `godog.TestSuite`).
- `cmd/extract-req-tags/` — the extraction script (wraps `internal/reqtags`).
