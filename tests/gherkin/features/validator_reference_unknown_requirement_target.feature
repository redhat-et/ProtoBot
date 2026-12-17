@req:REQ-VALIDATOR-00020
Feature: Validator rejects a relationship that targets an undeclared requirement
  REQ-VALIDATOR-00020: "If a requirement record's relationship target does
  not resolve to a declared requirement record, then the validator shall
  fail validation."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).
  Single-invariant fixture isolation: the relationship uses the allowed
  depends-on type, so the dangling target is the only avoidable
  diagnostic the fixture forces.

  Scenario: A relationship target does not resolve to a declared requirement
    Given a scratch specification checkout
    And requirement record "REQ-DEMO-00001.yaml" contains:
      """
      id: REQ-DEMO-00001
      type: ubiquitous
      text: The widget service shall respond to health checks.
      applies_to:
        scopes:
          - demo
      relationships:
        - type: depends-on
          target: REQ-MISSING-00001
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Requirement "REQ-MISSING-00001" at relationships[0].target is not declared.'
