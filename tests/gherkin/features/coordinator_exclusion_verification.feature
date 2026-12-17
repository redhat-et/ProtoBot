@req:REQ-COORD-00031
Feature: Trusted preflight verifies a human-approved source-ask exclusion before staging it

  One requirement per feature file: this file's Feature-level @req tag is
  the only association tooling may extract from it (see tests/gherkin/README.md).

  Coverage note for REQ-COORD-00031: REQ-COORD-00031 requires that, when
  trusted preflight verifies a human-approved exclusion, the coordinator
  confirms the linked review identifies the exact ask and the exclusion,
  confirms the author is human and holds write, maintain, or admin
  permission, and treats the link, an author's claim, or quoted approval
  alone as insufficient.

  The scenarios in this file call `scripts/verify_source_exclusions.py`'s
  `verify` subcommand -- the real production module the trusted preflight
  invokes after fetching a checklist exclusion's linked review comment and
  the linked author's repository permission -- against a fetched candidate
  varying exactly one check at a time from an otherwise-valid baseline
  (single-invariant fixture isolation): the baseline names the exact ask
  and states the exclusion, with a human, write-permission author.

  Scenario: A human write-level reviewer's exact ask-and-exclusion match is verified and staged
    Given a pull request #12 source-ask exclusion claim for "ASK-3" linked to a review comment whose author type is "User" and permission is "write", with comment body "Approved: ASK-3 is excluded because it is out of scope for V2."
    When trusted preflight verifies the exclusion claim
    Then the exclusion claim is verified and staged

  Scenario: A bot-authored exclusion claim is rejected even with an exact ask-and-exclusion match
    Given a pull request #12 source-ask exclusion claim for "ASK-3" linked to a review comment whose author type is "Bot" and permission is "write", with comment body "Approved: ASK-3 is excluded because it is out of scope for V2."
    When trusted preflight verifies the exclusion claim
    Then the exclusion claim is rejected, citing "not human"

  Scenario: An exclusion claim from an author without write-level permission is rejected
    Given a pull request #12 source-ask exclusion claim for "ASK-3" linked to a review comment whose author type is "User" and permission is "read", with comment body "Approved: ASK-3 is excluded because it is out of scope for V2."
    When trusted preflight verifies the exclusion claim
    Then the exclusion claim is rejected, citing "lacks write/maintain/admin permission"

  Scenario: A linked human reviewer's quoted approval alone, naming neither the ask nor the exclusion, is rejected
    Given a pull request #12 source-ask exclusion claim for "ASK-3" linked to a review comment whose author type is "User" and permission is "write", with comment body "Approved. LGTM overall."
    When trusted preflight verifies the exclusion claim
    Then the exclusion claim is rejected, citing "does not name the exact ask"

  Scenario: A linked human reviewer's comment naming the ask but stating no exclusion is rejected
    Given a pull request #12 source-ask exclusion claim for "ASK-3" linked to a review comment whose author type is "User" and permission is "write", with comment body "ASK-3 looks good, approved as written."
    When trusted preflight verifies the exclusion claim
    Then the exclusion claim is rejected, citing "does not state the exclusion"
