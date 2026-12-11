@req:REQ-COORD-00024
Feature: A source issue stays open while an approved ask is unverified
  docs/architecture.md, "Completion and closure" and "Source provenance": a source issue closes only
  when every approved ask is adequately implemented on current main, or
  is covered by a human-approved exclusion verified by trusted preflight.
  While any approved ask is neither, the coordinator keeps the source
  issue open, even when the coordinator agent asserts that the ask is
  satisfied (REQ-COORD-00024). `scripts/coordinator_admission.py`
  decides from the staged source-ask inventory alone; coordinator agent
  assertions are never consulted.

  Scenario: A requirement-mapped ask that is not passing on main keeps the issue open
    Given plain issue 201 is open and unmanaged
    And the source-ask inventory records ask "ASK-2" of issue 201 mapped to requirements "REQ-SRC-00001" as unverified
    When the admission plan is computed
    Then the plan emits no closure candidate for issue 201
    And the plan keeps source issue 201 open

  Scenario: One verified ask cannot cover a second unverified ask
    Given plain issue 202 is open and unmanaged
    And the source-ask inventory records ask "ASK-2" of issue 202 mapped to requirements "REQ-SRC-00001" as verified
    And the source-ask inventory records ask "ASK-4" of issue 202 mapped to requirements "REQ-SRC-00002" as unverified
    When the admission plan is computed
    Then the plan emits no closure candidate for issue 202

  Scenario: A verified requirement side cannot mask an unverified exclusion
    Given plain issue 203 is open and unmanaged
    And the source-ask inventory records ask "ASK-2" of issue 203 mapped to requirements "REQ-SRC-00001" as verified
    And the source-ask inventory records exclusion ask "ASK-3" of issue 203 as unverified
    When the admission plan is computed
    Then the plan emits no closure candidate for issue 203

  Scenario: A source issue is never closed when the inventory cannot be staged
    Given plain issue 204 is open and unmanaged
    And the source-ask inventory is not staged
    When the admission plan is computed
    Then the plan emits no closure candidate for issue 204
