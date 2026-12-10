@req:REQ-COORD-00014
Feature: A dependency cycle blocks dispatch and is flagged for replanning
  docs/architecture.md, "Scoped parallel admission and assignment lifetime"
  (point 1): if the dependency graph of scoped work contains a cycle,
  admission does not dispatch; the coordinator marks the involved managed
  issues `needs-replan` and reports the cycle for human replanning.

  REQ-COORD-00014 scope note:
  This requirement specifies that a dependency cycle blocks dispatch, marks
  involved issues needs-replan, and reports the cycle for human replanning.
  Under scripts/coordinator_admission.py, cycle blocking is member-specific:
  issues lying on cycles are marked needs-replan and blocked from admission,
  while uninvolved queued issues outside the cycle remain eligible for
  dispatch. Reporting the cycle for human replanning in the coordinator
  status summary is handled by coordinator_mutations.py status-comment.

  Scenario: Two managed issues with a mutual dependency are blocked
    Given managed issue 101 requires "REQ-CYC-00001" and depends on issue 102
    And managed issue 102 requires "REQ-CYC-00002" and depends on issue 101
    When the admission plan is computed
    Then the plan marks issue 101 "needs-replan"
    And the plan marks issue 102 "needs-replan"
    And the plan does not admit issue 101
    And the plan does not admit issue 102

  Scenario: An uninvolved queued issue is admitted while a cycle exists elsewhere
    Given managed issue 101 requires "REQ-CYC-00001" and depends on issue 102
    And managed issue 102 requires "REQ-CYC-00002" and depends on issue 101
    And managed issue 103 requires "REQ-CYC-00003" and has no dependencies
    When the admission plan is computed
    Then the plan marks issue 101 "needs-replan"
    And the plan marks issue 102 "needs-replan"
    And the plan does not admit issue 101
    And the plan does not admit issue 102
    And the plan admits issue 103
