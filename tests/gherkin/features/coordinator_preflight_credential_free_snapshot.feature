@req:REQ-COORD-00007
Feature: Trusted preflight stages a credential-free snapshot for sandbox upload

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00007: REQ-COORD-00007 requires that, once
  trusted preflight succeeds, the coordinator stages a credential-free
  snapshot of the specification, exact-main evidence report, issues, runs,
  pull requests, and verified review and exclusion data in the target
  checkout for sandbox upload, excluding persisted Git checkout
  credentials, token-bearing configuration or helper files, and host
  credential files.

  The scenario in this file plants every persisted-credential form the
  real pre-script's documented stripping step covers -- a
  `http.*.extraheader` entry, a `credential.helper` configuration,
  `insteadOf` and `pushInsteadOf` URL rewrites, embedded credentials in a
  remote URL, `.git-credentials`/`.netrc`/`_netrc`/`.git/credentials`
  files, and `.gh`/`.config/gh` runner CLI config directories -- in a
  fixture checkout, then runs the real
  `.fullsend/scripts/pre-protobot-coordinator.sh` and confirms every one of
  them is gone before the snapshot is staged (fixture non-vacuity: each
  credential form is planted so its removal assertion can actually fail if
  the stripping step is broken).

  Scenario: Persisted credentials are stripped and the snapshot is staged without them
    Given a coordinator preflight checkout with persisted Git credentials, an extraheader, and host credential files
    When trusted preflight runs
    Then preflight exits successfully
    And no persisted Git credential remains in the checkout
    And the credential-free snapshot is staged
