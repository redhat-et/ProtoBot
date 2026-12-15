@req:REQ-VALIDATOR-00007
Feature: Validator requires the obligation keyword exactly once
  REQ-VALIDATOR-00007: "The validator shall require a requirement record's
  text to contain the obligation keyword exactly once."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  The scenario text below still opens with "The ... shall ..." and so still
  matches the ubiquitous pattern shape, isolating the obligation-keyword
  count check this feature demonstrates from REQ-VALIDATOR-00006's
  pattern-shape check, which has its own feature file
  (validator_ears_pattern.feature).

  Scenario: A requirement record using "shall" twice fails validation
    Given a scratch specification checkout
    And requirement record "REQ-DEMO-00007.yaml" contains:
      """
      id: REQ-DEMO-00007
      type: ubiquitous
      text: The widget service shall respond to health checks and shall log errors.
      applies_to:
        scopes:
          - demo
      relationships: []
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'contains 2 occurrences of "shall", want exactly 1'
