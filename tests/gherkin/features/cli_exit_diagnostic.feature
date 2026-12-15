@req:REQ-VALIDATOR-00026
Feature: Validator exits with status 1 when validation reports a diagnostic

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Validator reports a diagnostic for a checkout with no Git history
    Given a checkout directory with no git history
    When a contributor invokes the validator command line
    Then the validator exits with status 1
