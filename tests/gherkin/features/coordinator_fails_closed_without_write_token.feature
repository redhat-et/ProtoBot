@req:REQ-COORD-00028
Feature: Coordinator post-script fails closed without write-level authorization

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: The post-script stops before applying any mutation when no write token is available
    Given a coordinator post-script run with no write-privileged GitHub token
    When the post-script runs
    Then it fails closed before applying any coordination mutation
