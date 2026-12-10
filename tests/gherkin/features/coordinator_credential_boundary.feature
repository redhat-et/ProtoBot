@req:REQ-COORD-00008
Feature: Coordinator harness and agent definition keep GitHub credentials out of the sandbox

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Harness integrity confirms the coordinator runs read-only with no credential-reaching tool
    Given the coordinator harness and agent definition in this checkout
    When harness integrity validates the coordinator's credential boundary
    Then the check confirms the read-only runtime declares no mutation tool
