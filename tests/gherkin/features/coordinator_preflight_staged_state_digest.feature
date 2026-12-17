@req:REQ-COORD-00003
Feature: Trusted preflight defers when the staged state is unchanged since the last processed run

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00003: REQ-COORD-00003 requires that while
  the staged-state digest equals the digest recorded by the last run that
  mutated coordination state, the coordinator defers without inference.

  The scenario in this file runs the real
  `.fullsend/scripts/pre-protobot-coordinator.sh` twice against the same
  fixture checkout: once to stage a snapshot and compute its digest, then
  again after recording that digest on a status-issue comment from a
  privileged author, the convention the pre-script's own digest-marker
  comment documents. The second run must defer -- citing the unchanged
  state -- rather than stage a redundant snapshot or proceed to inference.

  Scenario: An unchanged staged digest recorded on the status issue defers on the next run
    Given a coordinator preflight checkout that already staged a snapshot and recorded its digest on the status issue
    When trusted preflight runs again with no state change
    Then preflight defers citing the staged state is unchanged
