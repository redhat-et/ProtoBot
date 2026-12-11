@req:REQ-COORD-00023
Feature: Closure rechecks main HEAD and records the evaluated SHA
  docs/architecture.md, "Completion and closure": "Recheck HEAD before
  each issue closure, not just once per batch." When the coordinator
  closes an issue, it rechecks the latest main HEAD for that closure and
  records the evaluated SHA and supporting evidence and reviewer links in
  the closure comment (REQ-COORD-00023). `apply_closure_candidate` in
  `.fullsend/scripts/post-protobot-coordinator.sh` implements the recheck
  and the comment; this feature drives it against a stubbed GitHub API.

  Scenario: A main that advanced since evaluation defers the closure
    Given a closure candidate for issue 401 evaluated at main SHA "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    And the GitHub API reports main HEAD as "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    When the closure candidate is applied
    Then no issue was closed
    And no closure comment was posted

  Scenario: An unchanged main closes the issue with the evaluated SHA recorded
    Given a closure candidate for issue 402 evaluated at main SHA "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    And the GitHub API reports main HEAD as "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    When the closure candidate is applied
    Then the issue is closed as completed
    And the closure comment names the evaluated SHA "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
