@req:REQ-VALIDATOR-00028
Feature: Validator command line validates requirement and interface records

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Validator accepts a conforming checkout
    Given a specification checkout with no base-relative drift
    When a contributor invokes the validator command line
    Then the validator exits successfully
