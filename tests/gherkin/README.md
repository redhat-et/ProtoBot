# Gherkin test runner and `@req:<ID>` tag extraction

This module runs the Gherkin feature files that demonstrate ProtoBot
requirements and extracts their `@req:<ID>` associations and recorded
execution status, as described in
[`docs/architecture/ProtoBotV2.md`][protobotv2] ("Tests and requirement
evidence report", Appendix B). (ADR-0004 records V2 adoption and Open
Question 1.) `scripts/discover_go_modules.py` discovers every Go module in
the tree except the `tests/lint/fixtures` test data, and the
`go-module-checks` matrix job in `.github/workflows/ci-workflow.yaml` runs
the shared checks for each one. A new module needs no edit to that workflow
file for the shared checks (issue #628). The CI `evidence` job invokes the
runner through the `ci/` evidence task and
`scripts/generate_evidence_report.py`. `ci/README.md` documents the tasks.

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
worked example tagged `@req:REQ-VALIDATOR-00028`.

Note on REQ-VALIDATOR-00028 scope: `REQ-VALIDATOR-00028` supersedes the
retired `REQ-CLI-00001`, which specified validating both registered
artifacts and structured records (issue #417 tracks the remaining
legacy V1 CLI retirement work). `REQ-VALIDATOR-00028` narrows that
obligation to the requirement and interface records the V2 validator
actually reads. The scenario in `features/cli_validate.feature`
exercises the `validator` binary against those records on a clean
checkout, covering `REQ-VALIDATOR-00028`'s full scope.

## Step definition conventions

Godog registers every step pattern from every file in
`internal/steps/` into one global `ScenarioContext` (`steps.go`'s
`InitializeScenario`) and does not reject or warn on a duplicate regex at
registration time; a collision is only detected at run time, as
`godog.ErrAmbiguous`, when a scenario executes a step matching more than
one registered pattern (issue #1197). Before adding a new step:

- Search `internal/steps/` for an existing step with the same or a
  similar phrase before registering a new one. A near-duplicate ask
  (for example, another file already asserting "the validator exits
  with a failure") is a signal to reuse or narrow the existing step
  rather than add a second regex that matches the same scenario text.
- Use domain-qualified step phrases that name the action or subsystem
  under test (for example, "the validator exits with a failure against
  the comparison base") rather than overly broad, generic phrasing (for
  example, "the validator exits with a failure") that two unrelated
  features can both plausibly match.
- Use string literals for step patterns. Step patterns must be string
  literals (not identifiers, constants, or helper-function calls) so
  they can be inspected mechanically.

`internal/steps/steps_test.go` enforces this mechanically: it parses
every non-test `.go` file in `internal/steps/`, extracts the pattern
registered by each `ctx.Given`/`ctx.When`/`ctx.Then`/`ctx.Step` call, and
fails `go test ./...` with the offending pattern and file:line
location(s) if any pattern argument cannot be resolved as a string
literal, the literal cannot be unquoted, does not compile as a regular
expression, is not anchored with `^` and `$`, or is registered more
than once. It also verifies that every registered step pattern matches
at least one scenario step in `features/*.feature`, extracting scenario
step lines and failing if any pattern is unreferenced.

## Requirement Evidence Adequacy Standards

`ProtoBotV2.md` notes that the per-ID evidence report
("Per-ID evidence report" below) gives only mechanical coverage —
`scripts/generate_evidence_report.py` marks a requirement `passing` when
every collected scenario status is `passed`, with no judgment about
whether the scenario actually demonstrates the requirement. Human
review on pull request #985 caught three such gaps in the
`REQ-COORD-00013`/`00014`/`00015` scenarios (issue #997): a mutation of the
production filtering expression still passed because no assertion checked
the excluded case; a "does not fold" assertion could not have failed
because the fixture never staged the entity it claimed to exclude; and a
scenario asserting plan-generation behavior was worded to claim a broader,
unverified guarantee. The following standards apply to every `.feature`
file under `features/` and to review of pull requests that add or modify
one.

1. **Exclusion and Filtering Clauses Require Negative Assertions.** A
   scenario demonstrating a requirement that filters, excludes, or
   partitions entities (for example, settled versus unsettled work in
   `REQ-COORD-00015`) must include an explicit negative assertion verifying
   that each excluded identifier or action is absent from the emitted
   operations. An assertion that only checks the included items are present
   does not demonstrate the exclusion.
2. **Fixture Non-Vacuity for Negative Assertions.** When a scenario asserts
   that an entity is not affected (for example, "does not fold into the
   repair issue" or "is not paused"), its fixture must stage the relevant
   candidate entity (for example, an existing repair issue or a live
   assignment) so the negative assertion is capable of failing if the guard
   condition it demonstrates is broken. A negative assertion with no staged
   candidate is vacuous: it passes whether or not the guard exists.
3. **Layer Boundary Fidelity.** A scenario's steps and docstrings must
   assert only what the boundary under test executes (for example, plan
   generation, not post-script label application; cycle-member blocking,
   not bystander admission) and must not claim broader behavior than that
   boundary demonstrates. Claiming a broader guarantee requires staging the
   bystander or boundary scenario that actually exercises it.
4. **Single-Invariant Fixture Isolation.** A scenario demonstrating that
   the validator rejects an invalid condition (e.g., identifier reuse, a
   deleted record, text immutability drift, or a schema violation) must
   stage records that are otherwise valid and convention-compliant.
   Mutating orthogonal fields (such as using non-canonical file basenames
   or altering parsed text when demonstrating identifier reuse)
   introduces extraneous validation failures that obscure whether the
   specific invariant under test is isolated and properly asserted. When
   the invariant under test structurally forces a companion diagnostic
   (for example, an identifier-reuse fixture necessarily mismatches the
   new record's file basename against the reused identifier, because the
   only basename that would match is the canonical path the fixture just
   vacated), the fixture and its documentation must say so and must still
   eliminate every independently avoidable diagnostic.
5. **Action Clause Content Completeness.** When a requirement's action clause
   specifies that an output, comment, notification, or emitted record must
   include specific entities, identifiers, or data (for example, "summarize
   the failed or no-PR runs and the remaining untested scoped requirement IDs
   in the escalation comment" in `REQ-COORD-00041`), the scenario's assertions
   must explicitly verify that those mandated entities or identifiers appear
   in the emitted payload. Assertions that check only static boilerplate text,
   a generic status phrase, or a prefix (such as asserting only that a
   comment mentions "retry count") while omitting the required dynamic
   identifiers do not demonstrate the requirement and are vacuous against its
   obligation.

A feature file or review comment that cites these standards should name the
standard it applies ("negative assertion", "fixture non-vacuity", "layer
boundary fidelity", "single-invariant fixture isolation", or "action clause
content completeness") so authors and reviewers use the same terms.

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
tag-expression syntax (for example `--tags "@req:REQ-VALIDATOR-00028"`).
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
    "requirement_id": "REQ-VALIDATOR-00028",
    "feature": "Validator command line validates requirement and interface records",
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
