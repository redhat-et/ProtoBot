@req:REQ-COORD-00013
Feature: Scope stays frozen and live activity is inspected before acting
  docs/architecture.md, "Scoped parallel admission and assignment lifetime"
  (points 3-4): while a live run or linked pull request exists for a
  managed issue, its requirement scope stays frozen and the coordinator
  inspects current main evidence and live activity before continuing,
  closing, or releasing the assignment. Linking is explicit branch-name
  association (`agent/<issue>-...`), not reliance on a pull request's own
  closing keywords -- the fixture pull request below carries no closing
  reference at all and is still recognized as live, unsettled activity.

  REQ-COORD-00013 scope note:
  This requirement bundles keeping requirement scope frozen during live
  activity, inspecting current evidence and live activity, and recording
  explicit links. This feature demonstrates the frozen-scope precondition
  rejection in coordinator_mutations.py plan and live-activity inspection
  preventing repair-fold in coordinator_admission.py plan. Explicit link
  recording in coordination comments and digests is performed at the
  reporting layer outside these planning modules.

  Scenario: A failing active assignment with an open, non-closing pull request is paused, not folded
    Given the main evidence report is complete with "REQ-FRZ-00001" failing
    And the repair issue 510 covers "REQ-FRZ-00002"
    And managed issue 501 requires "REQ-FRZ-00001" and is labeled "assignment-active, ready-to-code"
    And issue 501 has an open pull request on branch "agent/501-fix"
    When the admission plan is computed
    Then the plan marks issue 501 "needs-replan"
    And the plan does not fold issue 501 into the repair issue

  Scenario: An update proposal against an active unsettled issue fails precondition check
    Given managed issue 502 requires "REQ-FRZ-00003" and is labeled "assignment-active, ready-to-code"
    And issue 502 has an open pull request on branch "agent/502-fix"
    When an update proposal is planned for issue 502
    Then mutation planning fails with a precondition error mentioning "unsettled: open pull request linked to #502"
