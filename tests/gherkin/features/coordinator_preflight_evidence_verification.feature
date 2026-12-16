@req:REQ-COORD-00002
Feature: Trusted preflight identifies and verifies the latest main evidence run and report

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00002: REQ-COORD-00002 requires trusted
  preflight to identify the latest completed main evidence run, verify its
  workflow, repository, branch, and SHA, and download and verify the
  report by artifact ID for SHA and completeness.

  The scenarios in this file run the real
  `.fullsend/scripts/pre-protobot-coordinator.sh` against a committed
  fixture checkout and a fake `gh` CLI. The first scenario confirms a
  fully-aligned run identifies the latest completed "CI Workflow" run on
  main, downloads its evidence artifact, and stages the verified,
  complete report naming the expected commit. The second confirms that
  when the downloaded artifact's bytes do not match the digest the
  Artifacts API reported for it, verification fails closed rather than
  trusting the unverified download -- `scripts/verify_evidence_artifact.py`
  does this integrity check, invoked from the real pre-script, not a
  reimplementation.

  Scenario: A fully-aligned run verifies and stages the latest main evidence report
    Given a coordinator preflight checkout aligned at its committed commit
    When trusted preflight runs
    Then preflight exits successfully
    And the staged snapshot carries the verified evidence report

  Scenario: An evidence artifact that fails its reported digest check is a hard failure
    Given a coordinator preflight checkout whose evidence artifact digest does not match the one the GitHub API reports
    When trusted preflight runs
    Then preflight fails closed reporting an evidence artifact integrity failure
