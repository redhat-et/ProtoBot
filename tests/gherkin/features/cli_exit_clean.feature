@req:REQ-VALIDATOR-00025
Feature: Validator exits with status 0 when validation completes without a diagnostic

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Validator completes a conforming checkout without a diagnostic
    Given a specification checkout with no base-relative drift
    When a contributor invokes the validator command line
    Then the validator exits with status 0
