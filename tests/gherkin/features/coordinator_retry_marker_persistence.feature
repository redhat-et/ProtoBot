@req:REQ-COORD-00042
Feature: The coordinator persists retry counts in one marker comment
  Architecture.md, "Re-dispatch and escalation": the coordinator
  initializes each admitted managed issue with one machine-readable
  marker comment recording zeroed preflight and no-PR retry counts and
  the last dispatched run identifier, and persists subsequent retry
  counts by updating that same marker comment in place rather than
  appending. `scripts/coordinator_redispatch.py`'s `render_marker`
  implements both the initial render and the in-place update's body, and
  `read_retry_marker` reads it back trusting only the coordinator's own
  identity.

  Scenario: A freshly admitted issue's marker records zeroed retry counts
    When the coordinator initializes the retry marker with 0 preflight and 0 no-PR retries and last run "run-100"
    Then the rendered marker reports 0 preflight and 0 no-PR retries and last run "run-100"

  Scenario: An in-place update re-renders the same marker with new counts
    When the coordinator initializes the retry marker with 2 preflight and 1 no-PR retries and last run "run-101"
    Then the rendered marker reports 2 preflight and 1 no-PR retries and last run "run-101"
