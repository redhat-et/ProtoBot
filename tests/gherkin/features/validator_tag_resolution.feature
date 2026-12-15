@req:REQ-VALIDATOR-00021
Feature: Validator resolves test association tags against active and retired requirements

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: A tag referencing an active requirement resolves
    Given a fixture checkout with an active requirement "REQ-FIXTURE-00001" tagged by a feature file
    When a contributor invokes the validator command line
    Then the validator exits successfully

  Scenario: A tag referencing a retired requirement resolves
    Given a fixture checkout with a retired requirement "REQ-FIXTURE-00002" tagged by a feature file
    When a contributor invokes the validator command line
    Then the validator exits successfully
