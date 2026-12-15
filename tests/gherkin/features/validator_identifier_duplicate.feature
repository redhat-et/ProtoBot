@req:REQ-VALIDATOR-00010
Feature: Validator rejects a requirement identifier declared more than once
  REQ-VALIDATOR-00010: "If two requirement records declare the same
  identifier, then the validator shall fail validation."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Two requirement records declaring the same identifier fail validation
    Given a scratch specification checkout
    And requirement record "REQ-DEMO-00010.yaml" contains:
      """
      id: REQ-DEMO-00010
      type: ubiquitous
      text: The widget service shall respond to health checks.
      applies_to:
        scopes:
          - demo
      relationships: []
      status: active
      """
    And requirement record "REQ-DEMO-00011.yaml" contains:
      """
      id: REQ-DEMO-00010
      type: ubiquitous
      text: The widget service shall also log every health check.
      applies_to:
        scopes:
          - demo
      relationships: []
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'is declared more than once'
