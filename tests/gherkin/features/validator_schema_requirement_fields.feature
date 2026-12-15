@req:REQ-VALIDATOR-00001
Feature: Validator requires every mandatory requirement record field
  REQ-VALIDATOR-00001: "The validator shall require each requirement record
  to declare id, type, text, applies_to, relationships, and status."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: A requirement record omitting its status field fails validation
    Given a scratch specification checkout
    And requirement record "REQ-DEMO-00001.yaml" contains:
      """
      id: REQ-DEMO-00001
      type: ubiquitous
      text: The widget service shall respond to health checks.
      applies_to:
        scopes:
          - demo
      relationships: []
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Required field "status" is missing.'
