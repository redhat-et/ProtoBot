@req:REQ-VALIDATOR-00029
Feature: Validator rejects interface names that are not well-formed single path segments
  REQ-VALIDATOR-00029: "If an interface record declares a non-empty name
  that is not a well-formed single path segment, then the validator
  shall fail validation."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: An interface record declaring a name with a path separator fails validation
    Given a scratch specification checkout
    And interface record "service.yaml" contains:
      """
      name: billing/api
      kind: http
      description: Billing API.
      """
    When a contributor invokes the validator command line against the scratch checkout
    Then the validator exits with a failure
    And the validator output mentions 'Interface name "billing/api" is invalid.'
