@req:REQ-VALIDATOR-00017
Feature: Validator rejects a newly introduced supersedes relationship whose predecessor was not retired in this change
  REQ-VALIDATOR-00017: "If a newly introduced supersedes relationship
  targets a requirement that was not retired in the same specification
  change, then the validator shall fail validation."

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).
  The predecessor is already retired in the comparison base itself, so
  its retirement predates this change: the new supersedes relationship
  does not retire it in this change, which is the condition under test.

  Scenario: A new supersedes relationship targets a predecessor retired before this change
    Given a specification checkout whose comparison base declares retired requirement "REQ-DEMO-00001"
    When the target checkout adds requirement "REQ-DEMO-00002" with a supersedes relationship targeting "REQ-DEMO-00001"
    And a contributor invokes the validator command line against the comparison base
    Then the validator exits with a failure against the comparison base
    And the validator reports "relationship.superseded_requirement_not_retired_in_change" for "REQ-DEMO-00001"
