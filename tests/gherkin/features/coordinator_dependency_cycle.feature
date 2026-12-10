@req:REQ-COORD-00014
Feature: A dependency cycle blocks dispatch and is flagged for replanning
  docs/architecture.md, "Scoped parallel admission and assignment lifetime"
  (point 1): if the dependency graph of scoped work contains a cycle,
  admission does not dispatch; the coordinator marks the involved managed
  issues `needs-replan` and reports the cycle for human replanning.

  Scenario: Two managed issues with a mutual dependency are blocked
    Given managed issue 101 requires "REQ-CYC-00001" and depends on issue 102
    And managed issue 102 requires "REQ-CYC-00002" and depends on issue 101
    When the admission plan is computed
    Then the plan marks issue 101 "needs-replan"
    And the plan marks issue 102 "needs-replan"
    And the plan does not admit issue 101
    And the plan does not admit issue 102
