@req:REQ-VALIDATOR-00009
Feature: Validator requires requirement identifiers to match REQ-<SCOPE>-<NNNNN>
  REQ-VALIDATOR-00009: "The validator shall require each requirement
  identifier to match the REQ-<SCOPE>-<NNNNN> format."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: A requirement record with a malformed identifier fails validation
    Given a scratch specification checkout
    And requirement record "REQ-demo-1.yaml" contains:
      """
      id: REQ-demo-1
      type: ubiquitous
      text: The widget service shall respond to health checks.
      applies_to:
        scopes:
          - demo
      relationships: []
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Requirement ID "REQ-demo-1" is invalid.'
