@req:REQ-COORD-00008
Feature: Coordinator harness and agent definition keep GitHub credentials out of the sandbox

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00008: REQ-COORD-00008 requires the coordinator
  to keep authenticated GitHub access and GitHub provider tokens out of the
  agent, sandbox, artifacts, logs, and untrusted content; permit no credential
  in the sandbox except the scoped workload identity federation (WIF)
  credential file and its OIDC token; keep coordinator credentials from the
  independently dispatched reviewer; and require judgments based only on the
  staged snapshot and model access.

  The scenarios in this file exercise the read-only sandbox boundary: harness
  integrity verifies that the coordinator's read-only runtime excludes bash
  and edit (permitting only read-runtime allowlist tools such as read and
  write), so credentials cannot be reached or exfiltrated from the agent
  sandbox. Dynamic enforcement of WIF credential-file scoping and OIDC token
  handling (ADR-0006), artifact and log leakage prevention, and reviewer
  credential isolation are enforced by caller and pre-script infrastructure
  and are not exercised by this static check.

  Scenario: Harness integrity confirms the coordinator runs read-only with no credential-reaching tool
    Given the coordinator harness and agent definition in this checkout
    When harness integrity validates the coordinator's credential boundary
    Then the check confirms the read-only runtime excludes bash and edit

  Scenario: Harness integrity rejects a coordinator agent definition that declares bash or edit
    Given fixture coordinator agent definitions declaring bash and edit
    When harness integrity validates the credential boundary of the fixture definitions
    Then the check rejects each definition and reports the mutation tool is not permitted
