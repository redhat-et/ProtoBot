@req:REQ-VALIDATOR-00014
Feature: Validator rejects a relationship declaring an unsupported type
  REQ-VALIDATOR-00014: "If a relationship declares a type other than
  depends-on, supersedes, or related-to, then the validator shall fail
  validation."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).
  Single-invariant fixture isolation: the relationship target names a
  declared, active requirement record so the unsupported type is the
  only avoidable diagnostic the fixture forces.

  Scenario: A relationship declaring an unsupported type fails validation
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
      status: active
      """
    And requirement record "REQ-DEMO-00002.yaml" contains:
      """
      id: REQ-DEMO-00002
      type: ubiquitous
      text: The widget service shall report its health status.
      applies_to:
        scopes:
          - demo
      relationships:
        - type: conflicts-with
          target: REQ-DEMO-00001
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Unsupported relationship type "conflicts-with"'
    And the validator output mentions 'Use depends-on, supersedes, or related-to.'
