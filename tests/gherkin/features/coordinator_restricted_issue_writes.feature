@req:REQ-COORD-00027
Feature: Coordinator post-script restricts writes to issue mutations, excluding pull requests

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: The restricted GitHub API helper refuses a pull request write
    Given the coordinator's restricted GitHub API helper
    When it is asked to delete a label on a pull request
    Then the call is refused and no pull request write occurs
