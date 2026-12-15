@req:REQ-VALIDATOR-00027
Feature: Validator exits with status 2 on an invalid or missing command-line argument

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Validator is invoked with no arguments
    Given a specification checkout with no base-relative drift
    When a contributor invokes the validator command line with no arguments
    Then the validator exits with status 2

  Scenario: Validator is invoked with an unrecognized argument
    Given a specification checkout with no base-relative drift
    When a contributor invokes the validator command line with an unrecognized argument
    Then the validator exits with status 2
