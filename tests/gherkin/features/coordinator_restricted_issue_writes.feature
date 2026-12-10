@req:REQ-COORD-00027
Feature: Coordinator post-script restricts writes to issue mutations, excluding pull requests

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00027: REQ-COORD-00027 requires the coordinator's
  trusted post-script to limit writes to allowed issue mutations and status
  updates, excluding pull request writes.

  The scenario in this file exercises the write-boundary enforcement in the
  post-script's gh_issue_api helper: API requests targeting pull request paths
  (such as modifying PR labels) are refused before invoking the GitHub CLI.
  Allowed issue operations (such as updating managed issue coordination labels
  or posting comments) follow the allowlist and are permitted.

  Scenario: The restricted GitHub API helper refuses a pull request write
    Given the coordinator's restricted GitHub API helper
    When it is asked to delete a label on a pull request
    Then the call is refused and no pull request write occurs
