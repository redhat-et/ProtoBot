@req:REQ-COORD-00025
Feature: The coordinator status issue is excluded from admission entirely
  docs/architecture.md and `scripts/coordinator_admission.py`'s
  `_managed_issues`: the coordinator excludes the coordinator status issue
  from triage, backlog, ready-to-code, and assignment-active dispatch. This
  feature demonstrates that exclusion clause of REQ-COORD-00025; the
  issue's rationale scopes this requirement to "status issue exclusion".
  The requirement's separate clause about a merged linked pull request not
  closing a source or managed issue is enforced by repository configuration
  (the disabled auto-close setting) and the non-closing PR/commit template
  controls under docs/architecture.md, "Completion and closure" -- outside
  this admission-planning module and this feature file.

  Scenario: A status issue carrying coordination labels is never dispatched, paused, or mentioned
    Given the coordinator status issue 1 carries the "queued, assignment-active" label
    When the admission plan is computed
    Then the plan mentions issue 1 nowhere
