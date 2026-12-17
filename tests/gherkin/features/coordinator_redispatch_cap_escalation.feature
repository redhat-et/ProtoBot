@req:REQ-COORD-00041
Feature: The coordinator escalates to needs-human once a retry cap is reached
  Architecture.md, "Re-dispatch and escalation": once the applicable retry
  count for a failed/cancelled or no-PR-untested outcome has already
  reached its cap, and the issue does not carry
  needs-human/needs-replan/queued/superseded, the coordinator halts
  automatic re-dispatch, removes the prior coordination label, applies
  needs-human, and posts a summary comment.
  `scripts/coordinator_redispatch.py`'s `decide_escalation` implements
  this decision.

  Scenario: A failed run escalates once the preflight retry cap is reached
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 3 preflight and 0 no-PR retries
    When the coordinator evaluates the run
    Then the coordinator escalates to "needs-human"
    And the escalation removes the "ready-to-code" label
    And the escalation comment mentions "retry count"

  Scenario: A failed run below the preflight retry cap does not escalate
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 2 preflight and 0 no-PR retries
    When the coordinator evaluates the run
    Then the coordinator does not escalate

  Scenario: A no-PR untested run escalates once the no-PR retry cap is reached
    Given the dispatched coder run concluded "success"
    And the run has no linked pull request
    And the issue scopes still-active requirement "REQ-COORD-00099"
    And the main evidence report is complete with "REQ-COORD-00099" untested
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 0 preflight and 2 no-PR retries
    When the coordinator evaluates the run
    Then the coordinator escalates to "needs-human"
    And the escalation removes the "ready-to-code" label
    And the escalation comment mentions "REQ-COORD-00099"

  Scenario: An issue already carrying needs-human is not escalated again
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the managed issue under evaluation is labeled "assignment-active, needs-human"
    And the issue has a retry marker from the coordinator recording 3 preflight and 0 no-PR retries
    When the coordinator evaluates the run
    Then the coordinator does not escalate
