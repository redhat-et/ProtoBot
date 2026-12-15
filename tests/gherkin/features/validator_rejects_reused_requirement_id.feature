@req:REQ-VALIDATOR-00012
Feature: Validator rejects reuse of a comparison-base requirement identifier

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Validator fails when a base requirement identifier is reused for a different record
    Given a specification checkout whose comparison base declares requirement "REQ-DEMO-00002"
    When the target checkout reuses requirement identifier "REQ-DEMO-00002" for a different record at "spec/requirements/REQ-DEMO-00099.yaml"
    And a contributor invokes the validator command line against the comparison base
    Then the validator exits with a failure against the comparison base
    And the validator reports "requirement.reused_id" for "REQ-DEMO-00002"
