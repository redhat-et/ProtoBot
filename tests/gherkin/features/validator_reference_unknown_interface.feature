@req:REQ-VALIDATOR-00019
Feature: Validator rejects a requirement that names an undeclared interface
  REQ-VALIDATOR-00019: "If a requirement record's applies_to.interfaces
  selector does not resolve to a declared interface record, then the
  validator shall fail validation."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).
  Single-invariant fixture isolation: no interface record declares
  "billing-api" anywhere in the checkout, so the dangling reference is the
  only avoidable diagnostic the fixture forces.

  Scenario: A requirement's applies_to.interfaces names an interface that is not declared
    Given a scratch specification checkout
    And requirement record "REQ-DEMO-00001.yaml" contains:
      """
      id: REQ-DEMO-00001
      type: ubiquitous
      text: The widget service shall respond to health checks.
      applies_to:
        interfaces:
          - billing-api
        scopes:
          - demo
      relationships: []
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Interface "billing-api" at applies_to.interfaces[0] is not declared.'
