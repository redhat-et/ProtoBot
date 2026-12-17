@req:REQ-COORD-00001
Feature: Trusted preflight verifies caller, checkout, and main SHA alignment before inference

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00001: REQ-COORD-00001 requires trusted
  preflight to verify, before inference, that the caller SHA, scripts SHA,
  checkout HEAD, and latest main all resolve to the same commit, aborting
  or deferring on a mismatch. The scripts SHA is the caller SHA by
  construction (the pre-script loads at the caller's checkout), so the
  pre-script's own alignment check compares the caller GITHUB_SHA, the
  target checkout's HEAD, and the GitHub API's latest main commit.

  The scenarios in this file run the real
  `.fullsend/scripts/pre-protobot-coordinator.sh` against a committed
  fixture checkout and a fake `gh` CLI, mirroring
  scripts/test_pre_protobot_coordinator.py's fixture shape, and confirm a
  disagreement anywhere among the three values defers the run (via the
  pre-script output protocol) rather than proceeding to inference.

  Scenario: A caller SHA that disagrees with the checkout and latest main defers
    Given a coordinator preflight checkout aligned at its committed commit
    When trusted preflight runs with caller GITHUB_SHA "dddddddddddddddddddddddddddddddddddddddd"
    Then preflight defers citing a SHA mismatch

  Scenario: A GitHub API latest-main commit that has advanced past the checkout defers
    Given a coordinator preflight checkout aligned at its committed commit
    When the GitHub API reports latest main has advanced past the checkout
    And trusted preflight runs
    Then preflight defers citing a SHA mismatch
