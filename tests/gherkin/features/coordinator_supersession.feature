@req:REQ-COORD-00019
Feature: Superseding a managed issue is recorded, not treated as delivery
  docs/architecture.md, "Planning, issue scope, and queue reconciliation": "A superseded issue is
  marked `superseded`, not completed, and only after its replacements
  exist. The coordinator then closes it; that closure records
  supersession, not delivery."

  REQ-COORD-00019 scope note:
  This feature exercises scripts/coordinator_mutations.py's build_plan
  supersede handling: a settled supersede proposal becomes a closure
  candidate carrying its replacement issue(s) and rationale -- the
  mechanics `.fullsend/scripts/post-protobot-coordinator.sh` uses to apply
  the `superseded` label and `state_reason=not_planned` (instead of
  `completed`) on closure, recording supersession rather than delivery --
  while an unsettled target is deferred rather than closed.
  scripts/validate_coordinator_proposal.py requires only a non-empty
  `replacement_issues` list; existence of replacements is enforced by the
  live check in .fullsend/scripts/post-protobot-coordinator.sh (around
  lines 357-373), not by the plan module. Applying the label and the
  closed state through the GitHub API happens at the trusted post-script's
  execution layer, outside this planning module.

  Scenario: A settled supersede proposal becomes a closure candidate naming its replacement
    Given managed issue 201 requires "REQ-SUP-00001" and has no dependencies
    And managed issue 202 requires "REQ-SUP-00002" and has no dependencies
    And a supersede proposal replaces issue 201 with issue 202 and rationale "requirement REQ-SUP-00001 was retired and replaced by REQ-SUP-00002"
    When the mutation plan is computed
    Then the plan supersedes issue 201 with replacement issue 202

  Scenario: An unsettled supersede target is deferred, not closed
    Given managed issue 203 requires "REQ-SUP-00003" and has no dependencies
    And managed issue 204 requires "REQ-SUP-00004" and has no dependencies
    And issue 203 has an open pull request on branch "agent/203-fix"
    And a supersede proposal replaces issue 203 with issue 204 and rationale "requirement REQ-SUP-00003 was retired and replaced by REQ-SUP-00004"
    When the mutation plan is computed
    Then the plan defers closure of issue 203
