@req:REQ-COORD-00039
Feature: A failed or cancelled run is bounded automatically retried
  Architecture.md, "Re-dispatch and escalation": a failed or cancelled
  dispatched coder run re-dispatches, up to 3 times, when the issue
  carries none of needs-human/needs-replan/queued/superseded, the latest
  main evidence report is complete with no failures, no run is live, no
  pull request is open, dependencies are satisfied, and at least 60
  minutes have elapsed since the previous dispatch.
  `scripts/coordinator_redispatch.py`'s `decide_redispatch` implements
  this eligibility.

  Scenario: A failed run is eligible once every guard clears
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the main evidence report is complete with no failing requirements
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 0 preflight and 0 no-PR retries
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the coordinator re-dispatches the coder

  Scenario: A needs-human label blocks automatic re-dispatch
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the main evidence report is complete with no failing requirements
    And the managed issue under evaluation is labeled "assignment-active, needs-human"
    And the issue has a retry marker from the coordinator recording 0 preflight and 0 no-PR retries
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the coordinator does not re-dispatch the coder

  Scenario: A preflight retry count at its cap blocks automatic re-dispatch
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the main evidence report is complete with no failing requirements
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 3 preflight and 0 no-PR retries
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the coordinator does not re-dispatch the coder

  Scenario: A live run blocks automatic re-dispatch
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the main evidence report is complete with no failing requirements
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 0 preflight and 0 no-PR retries
    And a coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the coordinator does not re-dispatch the coder

  Scenario: Fewer than 60 minutes since the previous dispatch blocks re-dispatch
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the main evidence report is complete with no failing requirements
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 0 preflight and 0 no-PR retries
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 30 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the coordinator does not re-dispatch the coder
