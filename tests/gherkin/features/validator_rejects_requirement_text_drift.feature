@req:REQ-VALIDATOR-00013
Feature: Validator rejects requirement text drift from the comparison base

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Validator fails when a requirement's parsed text differs from the comparison base
    Given a specification checkout whose comparison base declares requirement "REQ-DEMO-00003"
    When the target checkout changes the parsed text of requirement "REQ-DEMO-00003"
    And a contributor invokes the validator command line against the comparison base
    Then the validator exits with a failure against the comparison base
    And the validator reports "requirement.text_immutable" for "REQ-DEMO-00003"
