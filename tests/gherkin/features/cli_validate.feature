@req:REQ-CLI-00001
Feature: Specification check validates registered artifacts

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Validator accepts a conforming checkout
    Given a specification checkout with no base-relative drift
    When a contributor requests a specification check
    Then the validator exits successfully
