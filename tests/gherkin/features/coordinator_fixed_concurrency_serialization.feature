@req:REQ-COORD-00026
Feature: Coordinator caller workflow enforces one fixed, non-cancelling concurrency group across preflight, agent, and post

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00026: REQ-COORD-00026 requires the coordinator
  to configure the caller workflow with one fixed repository concurrency
  group, keep cancel-in-progress disabled, keep evidence and coder workflows
  out of that group, and give the reusable workflow it calls a different
  concurrency group from the caller workflow, so that every invocation --
  preflight, agent, and post-script execution -- is serialized.

  The scenario in this file parses the real
  .github/workflows/protobot-coordinator.yaml, .github/workflows/ci-workflow.yaml,
  and .github/workflows/fullsend.yaml files (and scans all other workflow files
  in .github/workflows/). It confirms the workflow-level concurrency group
  resolves to the fixed literal "protobot-coordinator" with cancel-in-progress
  disabled (isolating non-eligible runs with the per-run
  "protobot-coordinator-ignored-{run_id}" fallback), that no job in the caller
  workflow overrides concurrency with a per-job group (so the one fixed group
  spans preflight, agent, and post), that the group text never names the
  reusable workflow's own "fullsend-harness" group, and that no other workflow
  in .github/workflows/ -- including the evidence workflow (ci-workflow.yaml)
  and the coder shim workflow (fullsend.yaml) -- references the coordinator's
  group. The reusable workflow's own concurrency group is defined in an
  external, version-pinned repository and is not checked here.

  Scenario: The caller workflow's concurrency group is fixed, non-cancelling, spans the whole invocation, and excludes other workflows
    Given the coordinator caller workflow in this checkout
    When the caller's concurrency configuration is checked against the real workflow files
    Then the check confirms a fixed non-cancelling group with no per-job override that excludes other workflows
