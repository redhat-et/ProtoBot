@req:REQ-COORD-00043
Feature: A human action or a linked pull request transition resets retry counts
  Architecture.md, "Re-dispatch and escalation": retry counts reset on a
  human `/fs-code` comment, a coordinator-recorded linked pull request
  opening or closing, or a human coordination/assignment label edit.
  `scripts/coordinator_redispatch.py`'s `reset_retry_counts` implements
  the zeroed marker payload each of these triggers produces.

  Scenario Outline: <trigger> resets both retry counts to zero
    Given the issue has a retry marker from the coordinator recording 2 preflight and 1 no-PR retries
    When <trigger>
    Then the retry marker is reset to 0 preflight and 0 no-PR retries

    Examples:
      | trigger                                                              |
      | a human posts "/fs-code" on the issue                                |
      | a human adds or removes a coordination label on the issue            |
      | a pull request linked to the issue by the coordinator opens or closes |
