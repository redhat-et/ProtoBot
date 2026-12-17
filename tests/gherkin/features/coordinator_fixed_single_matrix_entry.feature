@req:REQ-COORD-00035
Feature: Coordinator caller constructs exactly one fixed matrix entry with no App token

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00035: REQ-COORD-00035 requires the
  coordinator caller to construct exactly one fixed matrix entry that
  recovery cannot replace with arbitrary entries or roles, to mint or
  receive no App token, and to receive no token through outputs or
  artifacts.

  The scenario in this file confirms the real
  .github/workflows/protobot-coordinator.yaml's workflow_dispatch trigger
  declares no inputs (so a manual or recovery run cannot supply matrix
  entries or roles), that the caller contains no artifact upload or
  download actions, that prepare job outputs are restricted to {matrix} and
  the coordinator job declares no outputs and consumes only that matrix,
  that step env keys follow an allowlisted shape with GH_TOKEN restricted to
  the ephemeral github.token, that the caller's text never references
  App-token minting markers, and that running the real "matrix" step script
  against a valid status issue produces exactly one matrix entry with the
  fixed agent "protobot-coordinator" and role "retro", with no token in the
  output line.

  Scenario: The caller's matrix step produces exactly one fixed agent and role entry with no App token and no recovery-supplied inputs
    Given the coordinator caller workflow and its matrix step in this checkout
    When the step is run against a valid status issue with no manual dispatch inputs available
    Then the check confirms exactly one fixed matrix entry naming the coordinator agent and retro role with no app token minted or emitted
