@req:REQ-COORD-00013
Feature: Scope stays frozen and live activity is inspected before acting
  docs/architecture.md, "Scoped parallel admission and assignment lifetime"
  (points 3-4): while a live run or linked pull request exists for a
  managed issue, its requirement scope stays frozen and the coordinator
  inspects current main evidence and live activity before continuing,
  closing, or releasing the assignment. Linking is explicit branch-name
  association (`agent/<issue>-...`), not reliance on a pull request's own
  closing keywords -- the fixture pull request below carries no closing
  reference at all and is still recognized as live, unsettled activity.

  Scenario: A failing active assignment with an open, non-closing pull request is paused, not folded
    Given the main evidence report is complete with "REQ-FRZ-00001" failing
    And managed issue 501 requires "REQ-FRZ-00001" and is labeled "assignment-active, ready-to-code"
    And issue 501 has an open pull request on branch "agent/501-fix"
    When the admission plan is computed
    Then the plan marks issue 501 "needs-replan"
    And the plan does not fold issue 501 into the repair issue
