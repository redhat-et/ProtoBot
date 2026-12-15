@req:REQ-VALIDATOR-00008
Feature: Validator rejects a requirement type outside the EARS taxonomy
  REQ-VALIDATOR-00008: "If a requirement record declares a type other than
  ubiquitous, event-driven, state-driven, unwanted-behavior,
  optional-feature, or complex, then the validator shall fail validation."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: A requirement record with an unrecognized type fails validation
    Given a scratch specification checkout
    And requirement record "REQ-DEMO-00008.yaml" contains:
      """
      id: REQ-DEMO-00008
      type: informational
      text: The widget service shall respond to health checks.
      applies_to:
        scopes:
          - demo
      relationships: []
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'unrecognized EARS type "informational"'
