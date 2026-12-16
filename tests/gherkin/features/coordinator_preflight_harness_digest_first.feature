@req:REQ-COORD-00029
Feature: Trusted preflight verifies the harness digest before anything else runs

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00029: REQ-COORD-00029 requires that, when
  trusted preflight starts, the coordinator verifies the materialized
  harness files match the recorded harness digest before executing any
  other trusted script or agent.

  The scenario in this file pins a `harness_digest` in `.fullsend/config.yaml`
  that does not match the materialized harness files, then runs the real
  `.fullsend/scripts/pre-protobot-coordinator.sh` (whose first substantive
  step is `scripts/verify_harness_digest.py`) and confirms it fails closed
  reporting the mismatch -- and, since the fixture's fake `gh` CLI records
  every invocation, that no GitHub API call was made first. The pre-script's
  next step after the digest check calls the GitHub API for SHA alignment,
  so an empty call log demonstrates the digest check ran, and failed,
  before any other trusted work in the script began.

  Scenario: A mismatched harness digest pin stops the run before any GitHub API call
    Given a coordinator preflight checkout with a harness digest pin that does not match the materialized files
    When trusted preflight runs
    Then preflight fails closed reporting a harness digest mismatch
    And preflight made no GitHub API call before failing
