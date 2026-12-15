@req:REQ-VALIDATOR-00004
Feature: Validator rejects a record field outside its schema
  REQ-VALIDATOR-00004: "If a requirement or interface record declares a
  field outside its schema, then the validator shall fail validation."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: A requirement record with an unrecognized field fails validation
    Given a scratch specification checkout
    And requirement record "REQ-DEMO-00004.yaml" contains:
      """
      id: REQ-DEMO-00004
      type: ubiquitous
      text: The widget service shall respond to health checks.
      applies_to:
        scopes:
          - demo
      relationships: []
      status: active
      owner: ops-team
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Unparsed field "owner" is not part of the V2 requirement schema.'
