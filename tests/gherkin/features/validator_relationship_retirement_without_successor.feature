@req:REQ-VALIDATOR-00018
Feature: Validator permits a requirement record to be retired without a superseding relationship
  REQ-VALIDATOR-00018: "The validator shall permit a requirement record to
  be retired without a superseding relationship."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: A retired requirement with no relationships passes validation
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
      status: retired
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits successfully against the scratch checkout
