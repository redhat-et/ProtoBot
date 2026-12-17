@req:REQ-COORD-00030
Feature: Coordinator caller reads the status issue from a repository variable and validates it belongs to the current repository

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00030: when the coordinator caller starts a
  run, REQ-COORD-00030 requires it to read the status issue number from
  repository process configuration or a repository variable rather than
  mint settings, and to validate that the status issue belongs to the
  current repository.

  The scenario in this file extracts the real "matrix" step script from
  .github/workflows/protobot-coordinator.yaml and runs it, unmodified,
  against a fake gh CLI: a status issue belonging to the current repository
  is accepted into a matrix entry, and the same issue number with a
  repository_url belonging to a different repository is rejected with a
  diagnostic naming the mismatch and produces no matrix output. The check
  also confirms the caller wires the issue number from the
  vars.FULLSEND_COORDINATOR_STATUS_ISSUE repository variable in the matrix
  step's env and that neither the step's env nor its script references
  mint settings.

  Scenario: The status issue validation step accepts the current repository's issue and rejects a foreign repository's issue
    Given the coordinator caller's status issue validation step in this checkout
    When the step is run against a status issue from the current repository and the same issue number from another repository
    Then the step admits the current-repository issue into one matrix entry and rejects the issue from another repository with no matrix output
