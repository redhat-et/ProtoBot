@req:REQ-COORD-00022
Feature: A managed issue stays open while a scoped requirement lacks passing evidence
  docs/architecture.md, "Completion and closure": a managed issue closes
  only when every still-active scoped requirement has adequate tests that
  all execute and pass in the ordinary latest-main report. When evidence
  is failing, missing, or incomplete, the coordinator keeps the issue
  open (REQ-COORD-00022). `scripts/coordinator_admission.py` evaluates
  completion closure for `assignment-active` issues against the staged
  latest-main evidence report.

  Scenario: A failing scoped requirement keeps the issue open
    Given managed issue 11 requires "REQ-KEEP-00001" and is labeled "assignment-active"
    And the main evidence report is complete with "REQ-KEEP-00001" failing
    When the admission plan is computed
    Then the plan emits no closure candidate for issue 11

  Scenario: A complete report that does not list the scoped requirement keeps the issue open
    Given managed issue 12 requires "REQ-KEEP-00002" and is labeled "assignment-active"
    And the main evidence report is complete with "REQ-OTHER-00001" passing
    When the admission plan is computed
    Then the plan emits no closure candidate for issue 12

  Scenario: An incomplete report cannot show the scoped requirement passing
    Given managed issue 13 requires "REQ-KEEP-00003" and is labeled "assignment-active"
    And the main evidence report is incomplete
    When the admission plan is computed
    Then the plan emits no closure candidate for issue 13

  Scenario: An absent report cannot show the scoped requirement passing
    Given managed issue 14 requires "REQ-KEEP-00004" and is labeled "assignment-active"
    And no main evidence report has been collected
    When the admission plan is computed
    Then the plan emits no closure candidate for issue 14
