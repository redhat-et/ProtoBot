@req:REQ-COORD-00046
Feature: An unreadable retry marker escalates to needs-human
  Architecture.md, "Re-dispatch and escalation": an absent, malformed, or
  untrusted-author retry marker comment escalates the issue to
  needs-human with a comment stating the marker is unreadable.
  `scripts/coordinator_redispatch.py`'s `read_retry_marker` classifies
  the failure mode and `decide_escalation` escalates on each.

  Scenario: An absent retry marker escalates
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has no retry marker comment
    When the coordinator evaluates the run
    Then the retry marker is unreadable with reason "absent"
    And the coordinator escalates to "needs-human"
    And the escalation comment mentions "retry marker is unreadable"

  Scenario: A malformed retry marker from the coordinator's own identity escalates
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a malformed retry marker comment from the coordinator
    When the coordinator evaluates the run
    Then the retry marker is unreadable with reason "malformed"
    And the coordinator escalates to "needs-human"

  Scenario: A well-formed marker posted by an untrusted author is rejected and escalates
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the managed issue under evaluation is labeled "assignment-active, ready-to-code"
    And the issue has a retry marker comment posted by "some-random-user" recording 0 preflight and 0 no-PR retries
    When the coordinator evaluates the run
    Then the retry marker is unreadable with reason "untrusted_author"
    And the coordinator escalates to "needs-human"

  Scenario: An issue already carrying needs-human is not escalated again for an unreadable marker
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the managed issue under evaluation is labeled "assignment-active, needs-human"
    And the issue has no retry marker comment
    When the coordinator evaluates the run
    Then the coordinator does not escalate

  Scenario: An issue carrying another coordination label escalates when the retry marker is unreadable
    Given the dispatched coder run concluded "failure"
    And the run has no linked pull request
    And the managed issue under evaluation is labeled "assignment-active, queued"
    And the issue has no retry marker comment
    When the coordinator evaluates the run
    Then the retry marker is unreadable with reason "absent"
    And the coordinator escalates to "needs-human"
    And the escalation removes the "queued" label
