@req:REQ-VALIDATOR-00023
Feature: Validator produces deterministic diagnostics for the same target and base

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Repeated validation of the same checkout and base reports identical diagnostics
    Given a fixture checkout with a feature file tagged "@req:REQ-FIXTURE-99998" that resolves to no requirement
    When a contributor invokes the validator command line
    Then the validator fails with diagnostic code "testtags.unresolved" naming "REQ-FIXTURE-99998"
    And running the validator again against the same checkout and base produces identical diagnostics
