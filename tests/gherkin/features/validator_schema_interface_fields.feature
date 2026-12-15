@req:REQ-VALIDATOR-00003
Feature: Validator requires every mandatory interface record field
  REQ-VALIDATOR-00003: "The validator shall require each interface record to
  declare name, kind, and description."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: An interface record omitting its kind field fails validation
    Given a scratch specification checkout
    And interface record "widget-api.yaml" contains:
      """
      name: widget-api
      description: HTTP API exposed by the widget service.
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Required field "kind" is missing.'
