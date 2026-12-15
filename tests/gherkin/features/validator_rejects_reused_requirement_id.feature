@req:REQ-VALIDATOR-00012
Feature: Validator rejects reuse of a comparison-base requirement identifier

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).
  Demonstrating identifier reuse at a new path structurally forces
  requirement.id_basename_mismatch as an unavoidable companion diagnostic,
  while single-invariant fixture isolation eliminates avoidable diagnostics
  (requirement.text_immutable and requirement.invalid_basename).

  Scenario: Validator fails when a base requirement identifier is reused for a different record
    Given a specification checkout whose comparison base declares requirement "REQ-DEMO-00002"
    When the target checkout reuses requirement identifier "REQ-DEMO-00002" for a different record at "spec/requirements/REQ-DEMO-00099.yaml"
    And a contributor invokes the validator command line against the comparison base
    Then the validator exits with a failure against the comparison base
    And the validator reports "requirement.reused_id" for "REQ-DEMO-00002"
    And the validator reports "requirement.id_basename_mismatch" for "REQ-DEMO-00002"
    And the validator does not report "requirement.text_immutable"
    And the validator does not report "requirement.invalid_basename"
