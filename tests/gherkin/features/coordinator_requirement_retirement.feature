@req:REQ-COORD-00020
Feature: A retired or replaced scoped requirement halts and replans its assignment
  docs/architecture.md, "Scoped parallel admission and assignment lifetime"
  (point 5): "If a scoped requirement retires or is replaced, stop new
  dispatch, mark `needs-replan`, and notify coder and reviewer. Keep the
  assignment active until existing activity is settled; then replan or
  supersede it. Never transfer old evidence to the replacement ID.
  Current specification governs merge, not the old assignment text."

  REQ-COORD-00020 scope note:
  This requirement bundles several clauses. This feature demonstrates two
  of them: (1) an active assignment's scope cannot be silently rewritten
  once its requirement retires -- coordinator_mutations.py's
  check_preconditions rejects an `update` action against an
  `assignment-active` issue, the same guard REQ-COORD-00013's feature
  exercises for live-activity freezing, forcing the coordinator onto the
  explicit `relabel` or `supersede` alternative this requirement names;
  and (2) the `relabel` alternative marks the issue `needs-replan` and
  posts a comment naming the replacement, which is this module's
  mechanism for "notify coder and reviewer". Stopping new dispatch for a
  needs-replan issue is enforced by coordinator_admission.py's candidate
  filter, which dispatches only issues whose coordination label is `queued`.
  The `supersede` alternative's mechanics are REQ-COORD-00019's feature;
  "keep the assignment active until settled" is handled by the supersede
  precondition and deferral path (demonstrated in REQ-COORD-00019's feature),
  not repeated here. Treating a replacement ID as uncovered until tests
  demonstrate it, and never transferring old evidence or test tags, follow
  from this codebase's immutable-requirement-ID model (docs/architecture.md,
  "Requirement text is immutable; replacement gets a new ID") and the
  `@req:<ID>` tagging convention (tests/gherkin/README.md): no code path
  here copies an old ID's association onto a new one, so there is no
  mechanism this feature could exercise to demonstrate that absence.

  Scenario: An active assignment cannot be silently rewritten once its requirement retires
    Given managed issue 801 requires "REQ-RET-00001" and is labeled "queued, assignment-active"
    When an update proposal is planned for issue 801
    Then mutation planning fails with a precondition error mentioning "carries 'assignment-active'"

  Scenario: The coordinator explicitly replans the old assignment and notifies coder and reviewer
    Given managed issue 802 requires "REQ-RET-00002" and is labeled "assignment-active, ready-to-code"
    And a relabel is proposed for issue 802 with rationale "REQ-RET-00002 was retired and replaced by REQ-RET-00003"
    When the mutation plan is computed
    Then the plan marks issue 802 "needs-replan"
    And the needs-replan comment for issue 802 mentions "REQ-RET-00003"
