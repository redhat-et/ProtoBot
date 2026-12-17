@req:REQ-VALIDATOR-00016
Feature: Validator rejects a supersedes relationship targeting a record that is not retired
  REQ-VALIDATOR-00016: "If a supersedes relationship targets a requirement
  record that is not retired, then the validator shall fail validation."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).
  Single-invariant fixture isolation: the predecessor record is otherwise
  valid and active, so its active status is the only avoidable diagnostic
  the fixture forces.

  Scenario: A supersedes relationship targets an active predecessor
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
        - type: supersedes
          target: REQ-DEMO-00001
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Superseded requirement "REQ-DEMO-00001" is not retired. Retire it in the same specification change.'
