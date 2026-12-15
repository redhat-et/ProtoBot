@req:REQ-VALIDATOR-00006
Feature: Validator requires requirement text to match its declared EARS pattern
  REQ-VALIDATOR-00006: "The validator shall require a requirement record's
  text to match the EARS pattern of its declared type."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  The scenario text below contains exactly one "shall", isolating the
  pattern-shape check this feature demonstrates from REQ-VALIDATOR-00007's
  obligation-keyword-count check, which has its own feature file
  (validator_ears_shall_count.feature).

  Scenario: A ubiquitous requirement whose text does not open with "The ... shall" fails validation
    Given a scratch specification checkout
    And requirement record "REQ-DEMO-00006.yaml" contains:
      """
      id: REQ-DEMO-00006
      type: ubiquitous
      text: Operators shall monitor the widget service continuously.
      applies_to:
        scopes:
          - demo
      relationships: []
      status: active
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'requirement text does not match the declared ubiquitous pattern'
