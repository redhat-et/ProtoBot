@req:REQ-VALIDATOR-00002
Feature: Validator requires applies_to to name an interface or scope
  REQ-VALIDATOR-00002: "The validator shall require each requirement record's
  applies_to to name at least one interface or scope."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: A requirement record with an empty applies_to fails validation
    Given a scratch specification checkout
    And requirement record "REQ-DEMO-00002.yaml" contains:
      """
      id: REQ-DEMO-00002
      type: ubiquitous
      text: The widget service shall respond to health checks.
      applies_to:
        interfaces: []
        scopes: []
      relationships: []
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'applies_to must name at least one interface or scope.'
