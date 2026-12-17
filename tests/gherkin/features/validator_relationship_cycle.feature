@req:REQ-VALIDATOR-00015
Feature: Validator rejects a cycle in the depends-on or supersedes relationships
  REQ-VALIDATOR-00015: "If the depends-on or supersedes relationships form
  a cycle, then the validator shall fail validation and identify the
  participating requirement identifiers."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).
  Single-invariant fixture isolation: both records use the allowed
  depends-on relationship type and resolve to each other, so the cycle is
  the only avoidable diagnostic the fixture forces.

  Scenario: Two requirements depending on each other form a cycle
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
          target: REQ-DEMO-00002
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
        - type: depends-on
          target: REQ-DEMO-00001
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'The depends-on relationship graph contains a cycle: REQ-DEMO-00001, REQ-DEMO-00002.'
