@req:REQ-VALIDATOR-00011
Feature: Validator rejects deletion of a comparison-base requirement identifier

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Validator fails when a base requirement identifier is deleted
    Given a specification checkout whose comparison base declares requirement "REQ-DEMO-00001"
    When the target checkout deletes the requirement record for "REQ-DEMO-00001"
    And a contributor invokes the validator command line against the comparison base
    Then the validator exits with a failure against the comparison base
    And the validator reports "requirement.deleted" for "REQ-DEMO-00001"
