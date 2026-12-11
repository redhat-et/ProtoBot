"""Tests for the coordinator preflight's source-ask exclusion verifier (#733)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import verify_source_exclusions as checker
else:
    import verify_source_exclusions as checker

SCRIPT = Path(__file__).resolve().with_name("verify_source_exclusions.py")

OWNER = "o"
REPO = "r"
EXCLUSION_URL = f"https://github.com/{OWNER}/{REPO}/pull/12#issuecomment-4567"


def _checklist_body(
    ask_id: str = "ASK-3",
    ask_text: str = "Support bulk import",
    url: str = EXCLUSION_URL,
    source_issue: int | None = 99,
    dash: str = "\u2014",
) -> str:
    closes = f"Closes #{source_issue}\n" if source_issue is not None else ""
    return (
        "## Summary\n\nDoes a thing.\n\n## Source-ask checklist\n\n"
        f"- [ ] {ask_id}: {ask_text} {dash} exclusion: {url}\n\n{closes}"
    )


def _verified_candidate(**overrides: object) -> dict[str, object]:
    candidate = {
        "pull_request": 12,
        "source_issue": 99,
        "ask_id": "ASK-3",
        "ask_text": "Support bulk import",
        "exclusion_url": EXCLUSION_URL,
        "link_kind": "issue_comment",
        "link_owner": OWNER,
        "link_repo": REPO,
        "link_number": 12,
        "link_id": 4567,
        "html_url": EXCLUSION_URL,
        "comment_body": "Confirmed: ASK-3 is excluded from this pull request.",
        "author_login": "maintainer",
        "author_type": "User",
        "permission": "write",
    }
    candidate.update(overrides)
    return candidate


class ClassifyLinkTests(unittest.TestCase):
    def test_review_comment_permalink(self) -> None:
        url = f"https://github.com/{OWNER}/{REPO}/pull/12#discussion_r123"
        self.assertEqual(
            checker.classify_link(url),
            {
                "kind": "review_comment",
                "owner": OWNER,
                "repo": REPO,
                "number": 12,
                "id": 123,
            },
        )

    def test_issue_comment_permalink_on_a_pull_request(self) -> None:
        self.assertEqual(
            checker.classify_link(EXCLUSION_URL)["kind"],  # type: ignore[index]
            "issue_comment",
        )

    def test_issue_comment_permalink_on_an_issue(self) -> None:
        url = f"https://github.com/{OWNER}/{REPO}/issues/12#issuecomment-4567"
        self.assertEqual(checker.classify_link(url)["kind"], "issue_comment")  # type: ignore[index]

    def test_review_permalink(self) -> None:
        url = f"https://github.com/{OWNER}/{REPO}/pull/12#pullrequestreview-789"
        self.assertEqual(checker.classify_link(url)["kind"], "review")  # type: ignore[index]

    def test_unrecognized_url_returns_none(self) -> None:
        self.assertIsNone(checker.classify_link("https://example.com/not-github"))

    def test_empty_url_returns_none(self) -> None:
        self.assertIsNone(checker.classify_link(""))
        self.assertIsNone(checker.classify_link(None))


class ParseChecklistItemsTests(unittest.TestCase):
    def test_extracts_an_em_dash_separated_item(self) -> None:
        items = checker.parse_checklist_items(_checklist_body(dash="\u2014"))
        self.assertEqual(
            items,
            [
                {
                    "ask_id": "ASK-3",
                    "ask_text": "Support bulk import",
                    "exclusion_url": EXCLUSION_URL,
                }
            ],
        )

    def test_extracts_a_hyphen_separated_item(self) -> None:
        items = checker.parse_checklist_items(_checklist_body(dash="--"))
        self.assertEqual(items[0]["ask_text"], "Support bulk import")
        self.assertEqual(items[0]["exclusion_url"], EXCLUSION_URL)

    def test_checked_box_item_is_also_extracted(self) -> None:
        body = _checklist_body().replace("[ ]", "[x]")
        self.assertEqual(len(checker.parse_checklist_items(body)), 1)

    def test_requirement_mapped_item_is_not_an_exclusion_item(self) -> None:
        body = "- [x] ASK-1: maps to requirement REQ-FOO-00001\n"
        self.assertEqual(checker.parse_checklist_items(body), [])

    def test_no_checklist_items_in_plain_prose(self) -> None:
        self.assertEqual(checker.parse_checklist_items("Just a description."), [])

    def test_unseparated_marker_does_not_hang_and_yields_nothing(self) -> None:
        # Regression: a rejected marker at the end of the line must not be
        # found again by the backward scan (previously non-terminating).
        body = (
            "- [ ] ASK-3: Support bulk import x "
            "exclusion: https://github.com/o/r/pull/12#issuecomment-4567\n"
        )
        self.assertEqual(checker.parse_checklist_items(body), [])

    def test_empty_body(self) -> None:
        self.assertEqual(checker.parse_checklist_items(""), [])
        self.assertEqual(checker.parse_checklist_items(None), [])


class ParseSourceIssueTests(unittest.TestCase):
    def test_closes_keyword(self) -> None:
        self.assertEqual(checker.parse_source_issue("Body text.\n\nCloses #99\n"), 99)

    def test_related_to_keyword(self) -> None:
        self.assertEqual(checker.parse_source_issue("Related to #42"), 42)

    def test_case_insensitive_and_first_match_wins(self) -> None:
        self.assertEqual(checker.parse_source_issue("fixes #5\ncloses #6"), 5)

    def test_prefers_closing_keyword_over_related_to(self) -> None:
        body_related_first = "Related to #5\n\nCloses #99\n"
        self.assertEqual(checker.parse_source_issue(body_related_first), 99)
        body_closing_first = "Closes #99\n\nRelated to #5\n"
        self.assertEqual(checker.parse_source_issue(body_closing_first), 99)

    def test_multiple_closing_references_first_match_wins(self) -> None:
        self.assertEqual(checker.parse_source_issue("Closes #10\nCloses #20"), 10)

    def test_no_reference_returns_none(self) -> None:
        self.assertIsNone(checker.parse_source_issue("No issue reference here."))
        self.assertIsNone(checker.parse_source_issue(None))


class DiscoverCandidatesTests(unittest.TestCase):
    def test_discovers_one_candidate_per_item_with_source_issue_and_link_fields(
        self,
    ) -> None:
        pull_requests = [{"number": 12, "body": _checklist_body()}]
        candidates = checker.discover_candidates(pull_requests)
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["pull_request"], 12)
        self.assertEqual(candidate["source_issue"], 99)
        self.assertEqual(candidate["ask_id"], "ASK-3")
        self.assertEqual(candidate["link_kind"], "issue_comment")
        self.assertEqual(candidate["link_owner"], OWNER)
        self.assertEqual(candidate["link_repo"], REPO)
        self.assertEqual(candidate["link_id"], 4567)

    def test_unrecognized_link_still_yields_a_candidate_with_null_link_fields(
        self,
    ) -> None:
        body = _checklist_body(url="https://example.com/review/1")
        candidates = checker.discover_candidates([{"number": 1, "body": body}])
        self.assertEqual(len(candidates), 1)
        self.assertIsNone(candidates[0]["link_kind"])

    def test_no_pull_requests_yields_no_candidates(self) -> None:
        self.assertEqual(checker.discover_candidates([]), [])

    def test_pull_request_without_a_checklist_yields_no_candidates(self) -> None:
        candidates = checker.discover_candidates(
            [{"number": 1, "body": "No checklist here."}]
        )
        self.assertEqual(candidates, [])


class VerifyCandidateTests(unittest.TestCase):
    def test_accepts_a_fully_verified_exclusion(self) -> None:
        ok, reason = checker.verify_candidate(_verified_candidate(), OWNER, REPO)
        self.assertTrue(ok, reason)
        self.assertEqual(reason, "")

    def test_rejects_a_missing_or_unclassified_link(self) -> None:
        candidate = _verified_candidate(link_kind=None)
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("recognized GitHub review/comment permalink", reason)

    def test_rejects_a_link_pointing_outside_this_repository(self) -> None:
        candidate = _verified_candidate(link_owner="someone-else")
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not point to this repository", reason)

    def test_rejects_a_link_pointing_to_a_different_pull_request(self) -> None:
        candidate = _verified_candidate(link_number=13, pull_request=12)
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not point to the claiming pull request", reason)

    def test_rejects_a_candidate_with_missing_pull_request_number(self) -> None:
        candidate = _verified_candidate(pull_request=None)
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not point to the claiming pull request", reason)

    def test_rejects_an_unfetchable_comment(self) -> None:
        candidate = _verified_candidate(comment_body=None)
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("could not be fetched", reason)

    def test_rejects_a_bot_author(self) -> None:
        candidate = _verified_candidate(author_type="Bot")
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("not human", reason)

    def test_rejects_insufficient_permission(self) -> None:
        candidate = _verified_candidate(permission="read")
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("lacks write/maintain/admin permission", reason)

    def test_accepts_maintain_and_admin_permission(self) -> None:
        for permission in ("maintain", "admin"):
            with self.subTest(permission=permission):
                candidate = _verified_candidate(permission=permission)
                ok, _reason = checker.verify_candidate(candidate, OWNER, REPO)
                self.assertTrue(ok)

    def test_rejects_a_comment_that_does_not_name_the_exact_ask(self) -> None:
        candidate = _verified_candidate(
            comment_body="Sounds fine, let's skip that one."
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not name the exact ask", reason)

    def test_rejects_a_comment_that_does_not_state_an_exclusion(self) -> None:
        candidate = _verified_candidate(
            comment_body="ASK-3 looks good, approved as written."
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not state the exclusion", reason)

    def test_rejects_a_comment_whose_fetched_html_url_belongs_to_different_pull_request(
        self,
    ) -> None:
        candidate = _verified_candidate(
            html_url=f"https://github.com/{OWNER}/{REPO}/pull/13#issuecomment-4567"
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not belong to the claiming pull request", reason)

    def test_rejects_a_comment_whose_fetched_html_url_has_mismatched_id(self) -> None:
        candidate = _verified_candidate(
            html_url=f"https://github.com/{OWNER}/{REPO}/pull/12#issuecomment-9999"
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("ID does not match the exclusion link", reason)

    def test_rejects_a_comment_with_mismatched_issue_url(self) -> None:
        candidate = _verified_candidate(
            issue_url=f"https://api.github.com/repos/{OWNER}/{REPO}/issues/13"
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not match the claiming pull request", reason)

    def test_rejects_a_comment_with_mismatched_pull_request_url(self) -> None:
        candidate = _verified_candidate(
            pull_request_url=f"https://api.github.com/repos/{OWNER}/{REPO}/pulls/13"
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not match the claiming pull request", reason)

    def test_rejects_ask_id_and_exclusion_keyword_in_different_statements(self) -> None:
        candidate = _verified_candidate(
            ask_id="ASK-3",
            comment_body="ASK-3 looks good. Unrelated note: ASK-4 is out of scope.",
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not state the exclusion", reason)

    def test_accepts_ask_id_and_exclusion_keyword_in_same_statement(self) -> None:
        candidate = _verified_candidate(
            ask_id="ASK-4",
            comment_body="ASK-3 looks good. Unrelated note: ASK-4 is out of scope.",
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertTrue(ok, reason)

    def test_rejects_a_comment_that_matches_ask_id_only_as_substring_prefix(
        self,
    ) -> None:
        candidate = _verified_candidate(
            ask_id="ASK-3",
            comment_body="Confirmed: ASK-30 is excluded from this pull request.",
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not name the exact ask", reason)

    def test_rejects_a_comment_with_longer_overlapping_ask_id_suffix(self) -> None:
        candidate = _verified_candidate(
            ask_id="ASK-3",
            comment_body="Confirmed: ASK-300 is excluded from this pull request.",
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)
        self.assertIn("does not name the exact ask", reason)

    def test_rejects_a_comment_with_alphanumeric_or_hyphen_overlap(self) -> None:
        for other_ask in ("TASK-3", "ASK-3-extra", "ASK-3_other"):
            with self.subTest(other_ask=other_ask):
                candidate = _verified_candidate(
                    ask_id="ASK-3",
                    comment_body=f"Confirmed: {other_ask} is excluded.",
                )
                ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
                self.assertFalse(ok)
                self.assertIn("does not name the exact ask", reason)

    def test_accepts_ask_id_with_various_boundary_punctuation(self) -> None:
        for body in (
            "(ASK-3) is excluded from this pull request.",
            "Exclusion note: ASK-3: excluded.",
            "Regarding [ASK-3], out of scope.",
        ):
            with self.subTest(body=body):
                candidate = _verified_candidate(ask_id="ASK-3", comment_body=body)
                ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
                self.assertTrue(ok, reason)

    def test_rejects_exclusion_statement_with_negation(self) -> None:
        negated_comments = (
            "ASK-3 is not excluded; it is required and will be implemented",
            "ASK-3 isn't excluded from this pull request.",
            "ASK-3 will not be excluded.",
            "ASK-3 won't be excluded.",
            "ASK-3 is never excluded.",
            "ASK-3: not excluded.",
            "ASK-3 is not out of scope.",
            "ASK-3 isn't out of scope.",
            "ASK-3 never out of scope.",
            "ASK-3 exclusion is not approved.",
            "ASK-3: exclusion rejected.",
            "ASK-3 exclusion: denied.",
            "ASK-3 exclusion: no.",
        )
        for comment in negated_comments:
            with self.subTest(comment=comment):
                candidate = _verified_candidate(ask_id="ASK-3", comment_body=comment)
                ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
                self.assertFalse(ok)
                self.assertIn("does not state the exclusion", reason)

    def test_accepts_positive_exclusion_with_unrelated_negation(self) -> None:
        candidate = _verified_candidate(
            ask_id="ASK-3",
            comment_body="ASK-3 is excluded because it does not affect v1.",
        )
        ok, reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertTrue(ok, reason)

    def test_an_authors_claim_alone_is_not_sufficient(self) -> None:
        """A claimed/quoted approval with no real fetch is rejected, not trusted."""
        candidate = _verified_candidate(
            comment_body="", author_type="User", permission="write"
        )
        ok, _reason = checker.verify_candidate(candidate, OWNER, REPO)
        self.assertFalse(ok)


class VerifyCandidatesTests(unittest.TestCase):
    def test_splits_accepted_and_rejected_with_expected_staged_fields(self) -> None:
        accepted = _verified_candidate()
        rejected = _verified_candidate(
            author_type="Bot", pull_request=13, link_number=13, ask_id="ASK-4"
        )
        verified, rejected_list = checker.verify_candidates(
            [accepted, rejected], OWNER, REPO
        )
        self.assertEqual(len(verified), 1)
        self.assertEqual(
            verified[0],
            {
                "source_issue": 99,
                "pull_request": 12,
                "ask_id": "ASK-3",
                "ask_text": "Support bulk import",
                "link": EXCLUSION_URL,
                "reviewer": "maintainer",
            },
        )
        self.assertEqual(len(rejected_list), 1)
        self.assertEqual(rejected_list[0]["pull_request"], 13)
        self.assertEqual(rejected_list[0]["ask_id"], "ASK-4")
        self.assertIn("not human", rejected_list[0]["reason"])

    def test_empty_candidates_yields_empty_lists(self) -> None:
        verified, rejected = checker.verify_candidates([], OWNER, REPO)
        self.assertEqual(verified, [])
        self.assertEqual(rejected, [])


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_discover_mode_writes_candidates(self) -> None:
        pull_requests_file = self.tmp / "prs.json"
        pull_requests_file.write_text(
            json.dumps([{"number": 12, "body": _checklist_body()}]), encoding="utf-8"
        )
        out_file = self.tmp / "candidates.json"
        result = self._run("discover", str(pull_requests_file), "--out", str(out_file))
        self.assertEqual(result.returncode, 0, result.stderr)
        candidates = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["ask_id"], "ASK-3")

    def test_verify_mode_writes_verified_and_rejected_outputs(self) -> None:
        candidates_file = self.tmp / "candidates.json"
        candidates_file.write_text(
            json.dumps([_verified_candidate(), _verified_candidate(author_type="Bot")]),
            encoding="utf-8",
        )
        verified_out = self.tmp / "verified.json"
        rejected_out = self.tmp / "rejected.json"
        result = self._run(
            "verify",
            str(candidates_file),
            "--expected-owner",
            OWNER,
            "--expected-repo",
            REPO,
            "--out",
            str(verified_out),
            "--rejected-out",
            str(rejected_out),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("REJECTED exclusion", result.stdout)
        verified = json.loads(verified_out.read_text(encoding="utf-8"))
        rejected = json.loads(rejected_out.read_text(encoding="utf-8"))
        self.assertEqual(len(verified), 1)
        self.assertEqual(len(rejected), 1)

    def test_inventory_out_writes_every_candidate_with_kind_and_verdict(self) -> None:
        candidates_file = self.tmp / "candidates.json"
        candidates_file.write_text(
            json.dumps(
                [
                    _verified_candidate(),
                    _verified_candidate(
                        author_type="Bot", ask_id="ASK-4", source_issue=98
                    ),
                ]
            ),
            encoding="utf-8",
        )
        verified_out = self.tmp / "verified.json"
        rejected_out = self.tmp / "rejected.json"
        inventory_out = self.tmp / "inventory.json"
        result = self._run(
            "verify",
            str(candidates_file),
            "--expected-owner",
            OWNER,
            "--expected-repo",
            REPO,
            "--out",
            str(verified_out),
            "--rejected-out",
            str(rejected_out),
            "--inventory-out",
            str(inventory_out),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        inventory = json.loads(inventory_out.read_text(encoding="utf-8"))
        self.assertEqual(len(inventory), 2)
        by_ask = {entry["ask_id"]: entry for entry in inventory}
        self.assertEqual(set(by_ask), {"ASK-3", "ASK-4"})
        for entry in inventory:
            self.assertEqual(entry["kind"], "exclusion")
            self.assertIn(entry["verified"], (True, False))
            self.assertIn("source_issue", entry)
            self.assertIn("pull_request", entry)
            self.assertIn("ask_text", entry)
            self.assertIn("link", entry)
        self.assertIs(by_ask["ASK-3"]["verified"], True)
        self.assertEqual(by_ask["ASK-3"]["reason"], "")
        self.assertIs(by_ask["ASK-4"]["verified"], False)
        self.assertIn("not human", by_ask["ASK-4"]["reason"])

    def test_default_behaviour_unchanged_when_inventory_out_is_absent(self) -> None:
        candidates_file = self.tmp / "candidates.json"
        candidates_file.write_text(
            json.dumps([_verified_candidate()]), encoding="utf-8"
        )
        verified_out = self.tmp / "verified.json"
        rejected_out = self.tmp / "rejected.json"
        result = self._run(
            "verify",
            str(candidates_file),
            "--expected-owner",
            OWNER,
            "--expected-repo",
            REPO,
            "--out",
            str(verified_out),
            "--rejected-out",
            str(rejected_out),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.tmp / "inventory.json").exists())
        verified = json.loads(verified_out.read_text(encoding="utf-8"))
        self.assertEqual(len(verified), 1)
        self.assertEqual(verified[0]["reviewer"], "maintainer")


class ScannerParityTests(unittest.TestCase):
    """Indented and blockquoted task lines are accepted."""

    def test_indented_task_line_is_discovered(self) -> None:
        body = (
            "  - [ ] ASK-3: Support bulk import — "
            "exclusion: https://github.com/o/r/pull/12#issuecomment-4567\n\n"
            "Closes #1\n"
        )
        items = checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in items], ["ASK-3"])

    def test_blockquoted_task_line_is_discovered(self) -> None:
        body = (
            "> - [ ] ASK-3: Support bulk import — "
            "exclusion: https://github.com/o/r/pull/12#issuecomment-4567\n\n"
            "Closes #1\n"
        )
        items = checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in items], ["ASK-3"])

    def test_unicode_whitespace_gap_is_discovered(self) -> None:
        body = (
            "-\u00a0[ ] ASK-3: Support bulk import — "
            "exclusion: https://github.com/o/r/pull/12#issuecomment-4567\n\n"
            "Closes #1\n"
        )
        items = checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in items], ["ASK-3"])


if __name__ == "__main__":
    unittest.main()


class PostMergeEditTests(unittest.TestCase):
    def test_post_merge_edit_rejects_the_claim(self) -> None:
        candidate = {
            "pull_request": 12,
            "source_issue": 99,
            "ask_id": "ASK-3",
            "ask_text": "x",
            "exclusion_url": "https://github.com/o/r/pull/12#discussion_r1",
            "link_kind": "review_comment",
            "link_owner": "o",
            "link_repo": "r",
            "link_number": 12,
            "link_id": 1,
            "post_merge_edit": True,
        }
        ok, reason = checker.verify_candidate(candidate, "o", "r")
        self.assertFalse(ok)
        self.assertIn("edited after merge", reason)

    def test_discovery_carries_the_flag_through(self) -> None:
        body = (
            "- [ ] ASK-3: Support bulk import — "
            "exclusion: https://github.com/o/r/pull/12#discussion_r1\n\nCloses #99\n"
        )
        candidates = checker.discover_candidates(
            [{"number": 12, "body": body, "post_merge_edit": True}]
        )
        self.assertEqual(candidates[0]["post_merge_edit"], True)
