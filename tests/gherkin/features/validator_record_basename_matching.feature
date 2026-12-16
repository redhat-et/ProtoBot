@req:REQ-VALIDATOR-00030
Feature: Validator requires requirement and interface file basenames to match their declared identifiers
  REQ-VALIDATOR-00030: "If a requirement record's file basename does not
  equal its declared id, or an interface record's file basename does
  not equal its declared name, then the validator shall fail
  validation."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: A requirement record's file basename differs from its declared id
    Given a scratch specification checkout
    And requirement record "REQ-CORE-00001.yaml" contains:
      """
      id: REQ-CORE-00002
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
    And the validator output mentions 'Requirement ID "REQ-CORE-00002" does not match file basename "REQ-CORE-00001".'

  Scenario: An interface record's file basename differs from its declared name
    Given a scratch specification checkout
    And interface record "service.yaml" contains:
      """
      name: billing-api
      kind: http
      description: Billing API.
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Interface name "billing-api" does not match file basename "service".'
