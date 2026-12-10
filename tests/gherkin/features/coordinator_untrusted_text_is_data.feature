@req:REQ-COORD-00004
Feature: Coordinator post-script treats untrusted text as data, not instructions

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Scenario: Adversarial GitHub API error text cannot inject terminal escapes or a workflow command
    Given adversarial text containing a terminal escape sequence and a GitHub Actions workflow command
    When the coordinator post-script logs that text as an error
    Then the logged output contains no raw terminal escape sequence and no line starts with the injected workflow command
