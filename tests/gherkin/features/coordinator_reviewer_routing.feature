@req:REQ-COORD-00017
Feature: Reviewer routing tokens open a source issue or flag a bad plan
  docs/architecture.md, "Planning, issue scope, and queue reconciliation":
  "When reconciling, the coordinator consumes the reviewer's routing
  tokens ([Fullsend reviewer](#fullsend-reviewer)). It opens or links a
  source issue for each `review-intent-gap` finding. It marks the managed
  issue `needs-replan` and replans for each `review-bad-plan` finding."

  REQ-COORD-00017 scope note:
  scripts/coordinator_mutations.py's build_plan emits the review-intent-gap
  mutation directly from the reviewer_routing entry: opening a new source
  issue, or commenting on an already-linked one. A review-bad-plan finding
  carries no direct mutation of its own; the pairing of a review-bad-plan
  finding with a relabel of the same managed issue is an agent-side
  convention with no module validation; check_preconditions and
  validate_coordinator_proposal.py validate each entry in isolation. This
  feature exercises both halves together, as a real proposal would pair
  them. Posting to the GitHub API and the reviewer's judgment that a
  finding warrants routing happen outside this deterministic planning
  module.

  Scenario: A review-intent-gap finding opens a new source issue
    Given reviewer routing reports a review-intent-gap finding on pull request 10 opening a new issue summarizing "The requirement text is ambiguous about concurrent dispatch"
    When the mutation plan is computed
    Then the plan opens a new issue whose body mentions "The requirement text is ambiguous about concurrent dispatch"

  Scenario: A review-intent-gap finding links an already-filed source issue
    Given issue 150 exists as an open issue
    And reviewer routing reports a review-intent-gap finding on pull request 11 linking to issue 150 summarizing "This gap was already filed as a source issue"
    When the mutation plan is computed
    Then the plan adds a comment on issue 150 mentioning "This gap was already filed as a source issue"

  Scenario: A review-bad-plan finding marks the managed issue needs-replan
    Given managed issue 160 requires "REQ-RTE-00001" and has no dependencies
    And reviewer routing reports a review-bad-plan finding for managed issue 160
    And a relabel is proposed for issue 160 with rationale "reviewer flagged the plan as not matching the specification scope"
    When the mutation plan is computed
    Then the plan marks issue 160 "needs-replan"
    And the needs-replan comment for issue 160 mentions "reviewer flagged the plan as not matching the specification scope"

  Scenario: A review-bad-plan finding for a non-existent managed issue fails precondition check
    Given reviewer routing reports a review-bad-plan finding for managed issue 161
    When the mutation plan is computed
    Then mutation planning fails with a precondition error mentioning "reviewer_routing[0].managed_issue: #161 is not an existing open issue"
