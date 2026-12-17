@req:REQ-COORD-00038
Feature: An unusable main evidence report fails closed for a no-PR success
  Architecture.md, "Re-dispatch and escalation": for a no-PR success, a
  main evidence report that is missing, incomplete, or records a
  collection error fails closed -- no re-dispatch or escalation action.
  `scripts/coordinator_redispatch.py`'s `classify_run_outcome` reports
  `OUTCOME_REPORT_UNUSABLE` in each case, and `decide_redispatch` and
  `decide_escalation` both take no action for it.

  Scenario: No main evidence report has been collected
    Given the dispatched coder run concluded "success"
    And the run has no linked pull request
    And the issue scopes still-active requirement "REQ-COORD-00099"
    And no main evidence report has been collected
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 0 preflight and 0 no-PR retries
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the run outcome is classified as "report_unusable_no_action"
    And the coordinator does not re-dispatch the coder
    And the coordinator does not escalate

  Scenario: The main evidence report is incomplete
    Given the dispatched coder run concluded "success"
    And the run has no linked pull request
    And the issue scopes still-active requirement "REQ-COORD-00099"
    And the main evidence report is incomplete
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 0 preflight and 0 no-PR retries
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the run outcome is classified as "report_unusable_no_action"
    And the coordinator does not re-dispatch the coder
    And the coordinator does not escalate

  Scenario: The main evidence report records a collection error
    Given the dispatched coder run concluded "success"
    And the run has no linked pull request
    And the issue scopes still-active requirement "REQ-COORD-00099"
    And the main evidence report records a collection error
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker from the coordinator recording 0 preflight and 0 no-PR retries
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the run outcome is classified as "report_unusable_no_action"
    And the coordinator does not re-dispatch the coder
    And the coordinator does not escalate

  Scenario: An unusable report takes no action even with an unreadable retry marker
    Given the dispatched coder run concluded "success"
    And the run has no linked pull request
    And the issue scopes still-active requirement "REQ-COORD-00099"
    And no main evidence report has been collected
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has no retry marker comment
    And no coder run is live for the issue
    And no pull request is linked to the issue
    And the issue's dependencies are satisfied
    And 90 minutes have elapsed since the issue's previous dispatch
    When the coordinator evaluates the run
    Then the run outcome is classified as "report_unusable_no_action"
    And the coordinator does not re-dispatch the coder
    And the coordinator does not escalate
