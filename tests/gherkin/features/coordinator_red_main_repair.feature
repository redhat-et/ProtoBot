@req:REQ-COORD-00015
Feature: Red main admits a single serialized repair assignment
  docs/architecture.md, "Scoped parallel admission and assignment lifetime"
  (point 6): when the latest main evidence report contains failures, the
  coordinator admits the failing requirement IDs not held by a live
  assignment as a single serialized repair assignment, dispatches no other
  implementation work while main is red, and only adds a live-held failing
  requirement to the repair issue once its live run and any open pull
  request are settled.

  Scenario: A failing requirement already held by a live assignment is paused, not repaired, and other dispatch halts
    Given the main evidence report is complete with "REQ-RED-00001" and "REQ-RED-00002" failing
    And managed issue 601 requires "REQ-RED-00002" and is labeled "assignment-active, ready-to-code"
    And issue 601 has an open pull request on branch "agent/601-fix"
    And managed issue 602 requires "REQ-OTHER-00001" and has no dependencies
    When the admission plan is computed
    Then the plan creates a repair issue covering "REQ-RED-00001"
    And the repair issue does not cover "REQ-RED-00002"
    And the plan marks issue 601 "needs-replan"
    And the plan does not admit issue 602

  Scenario: A live-held failing assignment does not fold into an existing repair issue and does not rewrite repair scope
    Given the main evidence report is complete with "REQ-RED-00004" and "REQ-RED-00005" failing
    And the repair issue 610 covers "REQ-RED-00004"
    And managed issue 604 requires "REQ-RED-00005" and is labeled "assignment-active, ready-to-code"
    And issue 604 has an open pull request on branch "agent/604-fix"
    When the admission plan is computed
    Then the plan marks issue 604 "needs-replan"
    And the plan does not fold issue 604 into the repair issue
    And the plan has no repair-fold closure candidates
    And the plan does not update the repair issue

  Scenario: A paused failing assignment is folded into the repair issue once settled
    Given the main evidence report is complete with "REQ-RED-00003" failing
    And managed issue 603 requires "REQ-RED-00003" and is labeled "assignment-active, ready-to-code, needs-replan"
    And the repair issue 610 covers "REQ-RED-00004"
    When the admission plan is computed
    Then the plan folds issue 603 into the repair issue
    And the plan updates the repair issue to cover "REQ-RED-00003"
