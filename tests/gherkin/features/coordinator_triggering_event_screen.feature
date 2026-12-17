@req:REQ-COORD-00036
Feature: Trusted preflight screens the triggering event before inference

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00036: REQ-COORD-00036 requires that, when
  trusted preflight runs, the coordinator verifies, before inference, that
  the triggering event is one of: a completion of the configured main
  evidence workflow (including a completion with failing tests); a
  dispatched coder run completion or failure; an unmerged close of a pull
  request linked to a live assignment; a state change on an issue or pull
  request relevant to a live assignment; or a manual workflow dispatch on
  main -- and stops the run before inference when the event is not
  allowed.

  The pre-script itself cannot see the original triggering event (the
  matrix it runs from carries only the status issue number); this
  screening is owned by the `prepare` job's `if:` condition in the real
  `.github/workflows/protobot-coordinator.yaml`
  (`scripts/test_coordinator_caller_workflow.py` keeps that condition and
  the workflow's concurrency-group expression equal). The scenarios here
  extract that real condition and evaluate it against fixture event
  contexts using the evaluator that test module already defines for this
  purpose, per tests/gherkin/README.md's note that a requirement enforced
  in a workflow file may need a static, fixture-based scenario. An
  unmerged pull request close and an issue/pull-request state change both
  reach this gate as a completed `fullsend` run (issue #371), so one
  scenario below exercises that shared path.

  Scenario: A completed main CI Workflow run allows the run to continue
    Given the triggering event is "a completed main CI Workflow push run"
    When trusted preflight's triggering-event screen evaluates it
    Then the screen allows the run to continue before inference

  Scenario: A completed main CI Workflow run with failing tests still allows the run to continue
    Given the triggering event is "a completed main CI Workflow push run with failing tests"
    When trusted preflight's triggering-event screen evaluates it
    Then the screen allows the run to continue before inference

  Scenario: A dispatched coder run completion or an issue/pull request state change allows the run to continue
    Given the triggering event is "a completed fullsend run for a dispatched coder run or issue/pull request state change"
    When trusted preflight's triggering-event screen evaluates it
    Then the screen allows the run to continue before inference

  Scenario: An issue state change relevant to a live assignment allows the run to continue
    Given the triggering event is "an issue closed event relevant to a live assignment"
    When trusted preflight's triggering-event screen evaluates it
    Then the screen allows the run to continue before inference

  Scenario: A manual workflow dispatch on main allows the run to continue
    Given the triggering event is "a manual workflow dispatch on main"
    When trusted preflight's triggering-event screen evaluates it
    Then the screen allows the run to continue before inference

  Scenario: A completed run of an unrelated workflow stops the run before inference
    Given the triggering event is "a completed run of an unrelated workflow"
    When trusted preflight's triggering-event screen evaluates it
    Then the screen stops the run before inference

  Scenario: A pull_request event stops the run before inference
    Given the triggering event is "a pull_request event"
    When trusted preflight's triggering-event screen evaluates it
    Then the screen stops the run before inference
