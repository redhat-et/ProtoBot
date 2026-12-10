@req:REQ-COORD-00033
Feature: An issue with live activity is never settled for closure
  docs/architecture.md, "Completion and closure": closure and removal of
  `assignment-active` must not orphan a live run or open pull request.
  `.fullsend/scripts/post-protobot-coordinator.sh` calls
  `coordinator_mutations.py check-settled` before closing any issue or
  removing `assignment-active`, and defers closure whenever that check
  fails.

  Scenario: An open pull request keeps the issue unsettled
    Given issue 701 has an open pull request on branch "agent/701-fix"
    When settlement is checked for issue 701
    Then settlement check fails

  Scenario: A live workflow run keeps the issue unsettled
    Given issue 702 has a live workflow run on branch "agent/702-fix"
    When settlement is checked for issue 702
    Then settlement check fails

  Scenario: No linked pull request or workflow run settles the issue
    Given issue 703 has no linked pull requests or workflow runs
    When settlement is checked for issue 703
    Then settlement check passes
