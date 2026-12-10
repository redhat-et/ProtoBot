@req:REQ-COORD-00006
Feature: A complete failing main evidence report is a valid gap
  docs/architecture.md, "Scoped parallel admission and assignment lifetime"
  (point 6): when the latest main evidence report contains failures, the
  coordinator admits the failing requirement IDs as a repair assignment --
  it treats them as real gaps to close, not noise to ignore.

  Scenario: A complete report with one failing requirement spawns a repair issue
    Given the main evidence report is complete with "REQ-GAP-00001" failing
    When the admission plan is computed
    Then the plan creates a repair issue covering "REQ-GAP-00001"
