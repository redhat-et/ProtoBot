@req:REQ-COORD-00012
Feature: Assignment-active persists across dispatch and is never reapplied blindly
  docs/architecture.md, "Scoped parallel admission and assignment lifetime"
  (point 2): dispatch marks `assignment-active` and applies `ready-to-code`
  together; `assignment-active` is the persistent scope reservation and
  survives failed runs, unmerged closes, and ambiguous dispatch until the
  coordinator settles the state. An already-active assignment is stable
  across repeated admission computation; the coordinator does not re-admit
  or pause it without cause.

  Scenario: A queued issue with no claimed requirement is admitted with both labels
    Given managed issue 402 requires "REQ-RUN-00002" and has no dependencies
    When the admission plan is computed
    Then the plan admits issue 402

  Scenario: An already-active assignment is never re-dispatched or paused without cause
    Given managed issue 401 requires "REQ-RUN-00001" and is labeled "assignment-active, ready-to-code"
    When the admission plan is computed
    And the admission plan is computed
    Then the plan does not admit issue 401
    And the plan does not mark issue 401 "needs-replan"
