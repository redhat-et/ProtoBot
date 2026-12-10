@req:REQ-COORD-00004
Feature: Coordinator post-script treats untrusted text as data, not instructions

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00004: REQ-COORD-00004 requires the coordinator
  to treat artifacts, model output, and staged issue, pull request, run, and
  evidence text as data rather than executable instructions.

  The scenario in this file exercises log sanitization in the coordinator's
  post-script: untrusted text (such as adversarial GitHub API error output or
  model/issue text) passed to log_error has ANSI terminal escape sequences
  stripped and leading GitHub Actions workflow commands defused before being
  emitted. Other facets of data-only treatment, such as structured JSON
  parsing and non-executable handling of artifacts and run records, are
  enforced elsewhere in coordinator tooling and are not exercised by this
  scenario.

  Scenario: Adversarial GitHub API error text cannot inject terminal escapes or a workflow command
    Given adversarial text containing a terminal escape sequence and a GitHub Actions workflow command
    When the coordinator post-script logs that text as an error
    Then the logged output contains no raw terminal escape sequence and no line starts with the injected workflow command
