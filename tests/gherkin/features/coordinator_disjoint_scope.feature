@req:REQ-COORD-00011
Feature: Admission checks dependencies and scope overlap before dispatch
  docs/architecture.md, "Scoped parallel admission and assignment lifetime"
  (point 1): the coordinator checks dependencies, requirement scope, and
  active assignment labels before dispatch, and at most one active
  assignment may hold a requirement ID at a time.

  Scenario: A requirement already held by an active assignment is not admitted again
    Given managed issue 301 requires "REQ-DUP-00001" and is labeled "assignment-active, ready-to-code"
    And managed issue 302 requires "REQ-DUP-00001" and has no dependencies
    When the admission plan is computed
    Then the plan does not admit issue 302

  Scenario: A managed issue with an unresolved dependency is not admitted
    Given managed issue 310 requires "REQ-DEP-00001" and depends on issue 311
    And managed issue 311 requires "REQ-DEP-00002" and has no dependencies
    When the admission plan is computed
    Then the plan does not admit issue 310
    And the plan admits issue 311
