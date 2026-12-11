@req:REQ-COORD-00034
Feature: A source issue closes when every approved ask is verified
  docs/architecture.md, "Completion and closure" and "Source provenance": a source issue closes once
  every approved ask is adequately implemented on current main by the
  independent reviewer, or is covered by a human-approved exclusion
  verified by trusted preflight. The coordinator then closes the source
  issue (REQ-COORD-00034). `scripts/coordinator_admission.py` emits a
  closure candidate with reason `source-completion`; the post-script
  rechecks main HEAD and closes the issue as completed.

  Scenario: A single verified requirement-mapped ask closes the source issue
    Given plain issue 301 is open and unmanaged
    And the source-ask inventory records ask "ASK-2" of issue 301 mapped to requirements "REQ-SRC-00001" as verified
    When the admission plan is computed
    Then the plan emits a source-completion closure candidate for issue 301
    And the plan closure rationale for issue 301 mentions "REQ-SRC-00001"

  Scenario: Verified asks of both kinds close the issue with reviewer adequacy links
    Given plain issue 302 is open and unmanaged
    And the source-ask inventory records ask "ASK-2" of issue 302 mapped to requirements "REQ-SRC-00001" as verified
    And the source-ask inventory records exclusion ask "ASK-3" of issue 302 as verified
    And the staged review comments include a comment on pull request 44 mentioning issue 302 with url "https://github.com/example/repo/pull/44#issuecomment-9"
    When the admission plan is computed
    Then the plan emits a source-completion closure candidate for issue 302
    And the closure candidate for issue 302 carries a reviewer link to "https://github.com/example/repo/pull/44#issuecomment-9"

  Scenario: An open pull request linked via the agent/<N>- branch defers closure
    Given plain issue 303 is open and unmanaged
    And the source-ask inventory records ask "ASK-2" of issue 303 mapped to requirements "REQ-SRC-00001" as verified
    And issue 303 has an open pull request on branch "agent/303-fix"
    When the admission plan is computed
    Then the plan emits no closure candidate for issue 303
