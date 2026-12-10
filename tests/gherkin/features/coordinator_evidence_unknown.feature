@req:REQ-COORD-00005
Feature: Unknown main evidence is never treated as a usable signal
  docs/architecture.md, "Evidence report": missing, incomplete, or
  infrastructure/collection-error evidence is unknown and cannot support
  closure or evidence-driven admission. `coordinator_admission.py`'s
  `failing_requirement_ids` only reads failing IDs out of a report whose
  `status` is exactly `"complete"`, so a report short of that never halts
  ordinary dispatch or spawns a red-main repair assignment.

  Scenario: No main evidence report has been collected
    Given no main evidence report has been collected
    And managed issue 201 requires "REQ-UNK-00001" and has no dependencies
    When the admission plan is computed
    Then the plan does not create a repair issue
    And the plan admits issue 201

  Scenario: The main evidence report is incomplete
    Given the main evidence report is incomplete
    And managed issue 202 requires "REQ-UNK-00002" and has no dependencies
    When the admission plan is computed
    Then the plan does not create a repair issue
    And the plan admits issue 202

  Scenario: The main evidence report records an infrastructure collection error
    Given the main evidence report records a collection error
    And managed issue 203 requires "REQ-UNK-00003" and has no dependencies
    When the admission plan is computed
    Then the plan does not create a repair issue
    And the plan admits issue 203
