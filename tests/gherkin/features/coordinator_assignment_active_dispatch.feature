@req:REQ-COORD-00012
Feature: Assignment-active persists across dispatch and is never reapplied blindly
  docs/architecture.md, "Scoped parallel admission and assignment lifetime"
  (point 2): dispatch marks `assignment-active` and applies `ready-to-code`
  together; `assignment-active` is the persistent scope reservation and
  survives failed runs, unmerged closes, and ambiguous dispatch until the
  coordinator settles the state. An already-active assignment is stable
  across repeated admission computation; the coordinator does not re-admit
  or pause it without cause.

  Layer boundary note:
  The admission plan emits `admit_issue` mutation operations for unclaimed
  queued issues. Applying `assignment-active` and `ready-to-code` labels to
  the underlying GitHub issue is performed at the mutation execution layer
  (in .fullsend/scripts/post-protobot-coordinator.sh), not within the
  admission plan computation itself.

  REQ-COORD-00012 scope note:
  This requirement bundles label sequencing (assignment-active before
  ready-to-code with an App token), retention of assignment-active across
  run failure/cancellation or unmerged pull request closure, and admission
  stability. This feature exercises admission plan behavior: emitting
  admit_issue for queued issues and never re-admitting or pausing an
  already-active assignment. Downstream label ordering and lifetime retention
  across failed runs or closed PRs are enforced at the execution and workflow
  layer.

  Scenario: A queued unclaimed issue is admitted
    Given managed issue 402 requires "REQ-RUN-00002" and has no dependencies
    When the admission plan is computed
    Then the plan admits issue 402

  Scenario: An already-active assignment is never re-dispatched or paused without cause
    Given managed issue 401 requires "REQ-RUN-00001" and is labeled "assignment-active, ready-to-code"
    When the admission plan is computed
    Then the plan does not admit issue 401
    And the plan does not mark issue 401 "needs-replan"
