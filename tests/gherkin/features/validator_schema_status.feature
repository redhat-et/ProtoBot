@req:REQ-VALIDATOR-00005
Feature: Validator restricts requirement status to active or retired
  REQ-VALIDATOR-00005: "The validator shall restrict a requirement record's
  status to active or retired."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: A requirement record with an unsupported status fails validation
    Given a scratch specification checkout
    And requirement record "REQ-DEMO-00005.yaml" contains:
      """
      id: REQ-DEMO-00005
      type: ubiquitous
      text: The widget service shall respond to health checks.
      applies_to:
        scopes:
          - demo
      relationships: []
      status: deprecated
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Unsupported status "deprecated". Use active or retired.'
