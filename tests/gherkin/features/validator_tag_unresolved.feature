@req:REQ-VALIDATOR-00022
Feature: Validator rejects test association tags that do not resolve to a known requirement

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: A tag referencing an unknown requirement ID fails validation
    Given a fixture checkout with a feature file tagged "@req:REQ-FIXTURE-99999" that resolves to no requirement
    When a contributor invokes the validator command line
    Then the validator fails with diagnostic code "testtags.unresolved" naming "REQ-FIXTURE-99999"
