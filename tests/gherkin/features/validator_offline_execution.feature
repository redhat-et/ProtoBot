@req:REQ-VALIDATOR-00024
Feature: Validator validates a checkout without contacting a network service

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note: the validator module imports no "net" or "net/*" package
  (verified below), so no code path in the binary can open a network
  connection; the successful validation that precedes it demonstrates the
  binary still completes the checkout comparison with that guarantee held.

  Scenario: Validator binary has no path to a network package and validates the checkout
    Given a specification checkout with no base-relative drift
    When a contributor invokes the validator command line
    Then the validator exits successfully
    And the validator binary does not depend on any network package
