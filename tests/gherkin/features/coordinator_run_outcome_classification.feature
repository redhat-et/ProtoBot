@req:REQ-COORD-00037
Feature: The coordinator classifies a dispatched coder run's ended outcome
  Architecture.md, "Re-dispatch and escalation": the coordinator classifies
  the last ended run as a failed or cancelled conclusion, a success with a
  linked pull request, a no-PR success with an untested still-active
  scoped requirement in a complete main evidence report, or a no-PR
  success with no untested still-active scoped requirement.
  `scripts/coordinator_redispatch.py`'s `evaluate` subcommand implements
  this classification.

  Scenario: A failed run is classified as a failed or cancelled conclusion
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    When the coordinator evaluates the run
    Then the run outcome is classified as "failed_or_cancelled"

  Scenario: A cancelled run is classified as a failed or cancelled conclusion
    Given the dispatched coder run concluded "cancelled"
    And the run has a linked pull request
    When the coordinator evaluates the run
    Then the run outcome is classified as "failed_or_cancelled"

  Scenario: A successful run with a linked pull request takes no action
    Given the dispatched coder run concluded "success"
    And the run has a linked pull request
    When the coordinator evaluates the run
    Then the run outcome is classified as "success_with_pr"

  Scenario: A successful no-PR run with an untested scoped requirement
    Given the dispatched coder run concluded "success"
    And the run has no linked pull request
    And the issue scopes still-active requirement "REQ-COORD-00099"
    And the main evidence report is complete with "REQ-COORD-00099" untested
    When the coordinator evaluates the run
    Then the run outcome is classified as "success_no_pr_untested"

  Scenario: A successful no-PR run with every scoped requirement tested
    Given the dispatched coder run concluded "success"
    And the run has no linked pull request
    And the issue scopes still-active requirement "REQ-COORD-00099"
    And the main evidence report is complete with "REQ-COORD-00099" passing
    When the coordinator evaluates the run
    Then the run outcome is classified as "success_no_pr_tested"
