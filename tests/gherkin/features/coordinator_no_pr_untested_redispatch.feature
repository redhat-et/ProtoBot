@req:REQ-COORD-00040
Feature: A no-PR success with untested scope is bounded automatically retried
  Architecture.md, "Re-dispatch and escalation": a no-PR success with a
  still-active scoped requirement untested re-dispatches, up to 2 times,
  under the same guards as a failed run, and the coordinator posts a
  comment naming each untested requirement ID and the `@req:`-tagged
  Gherkin evidence convention. `scripts/coordinator_redispatch.py`'s
  `decide_redispatch` implements this eligibility and comment.

  Scenario: A no-PR untested run is eligible and names the untested requirement
    Given the dispatched coder run concluded "success"
    And the run has no linked pull request
    And the issue scopes still-active requirement "REQ-COORD-00099"
    And the main evidence report is complete with "REQ-COORD-00099" untested
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 0 preflight and 0 no-PR retries
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the coordinator re-dispatches the coder
    And the re-dispatch comment names requirement "REQ-COORD-00099"
    And the re-dispatch comment mentions the "@req:" convention

  Scenario: A no-PR retry count at its cap blocks automatic re-dispatch
    Given the dispatched coder run concluded "success"
    And the run has no linked pull request
    And the issue scopes still-active requirement "REQ-COORD-00099"
    And the main evidence report is complete with "REQ-COORD-00099" untested
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 0 preflight and 2 no-PR retries
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the coordinator does not re-dispatch the coder

  Scenario: A queued label blocks automatic re-dispatch
    Given the dispatched coder run concluded "success"
    And the run has no linked pull request
    And the issue scopes still-active requirement "REQ-COORD-00099"
    And the main evidence report is complete with "REQ-COORD-00099" untested
    And the managed issue under evaluation is labeled "assignment-active, queued"
    And the issue has a retry marker from the coordinator recording 0 preflight and 0 no-PR retries
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the coordinator does not re-dispatch the coder
