"""Tests for the coordinator preflight's source-ask requirements verifier (#983)."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

if __package__:
    from scripts import verify_source_exclusions as exclusion_checker
    from scripts import verify_source_requirements as checker
    from scripts.validate_coordinator_proposal import REQUIREMENT_ID_PATTERN
else:
    import verify_source_exclusions as exclusion_checker
    import verify_source_requirements as checker
    from validate_coordinator_proposal import REQUIREMENT_ID_PATTERN

SCRIPT = Path(__file__).resolve().with_name("verify_source_requirements.py")

REQ_A = "REQ-COORD-00022"
REQ_B = "REQ-COORD-00023"
REQ_UNKNOWN = "REQ-COORD-99999"


def _checklist_body(
    ask_id: str = "ASK-2",
    ask_text: str = "Add bulk export",
    ids: str = f"{REQ_A}, {REQ_B}",
    source_issue: int | None = 99,
    dash: str = "—",
    keyword: str = "requirements",
) -> str:
    closes = f"Closes #{source_issue}\n" if source_issue is not None else ""
    return (
        "## Summary\n\nDoes a thing.\n\n## Source-ask checklist\n\n"
        f"- [ ] {ask_id}: {ask_text} {dash} {keyword}: {ids}\n\n{closes}"
    )


def _complete_report(passing: tuple[str, ...] = (REQ_A, REQ_B)) -> dict:
    return {
        "status": "complete",
        "requirements": [
            {"requirement_id": req, "status": "passing"} for req in passing
        ],
    }


def _candidate(**overrides: object) -> dict:
    candidate = {
        "pull_request": 12,
        "source_issue": 99,
        "ask_id": "ASK-2",
        "ask_text": "Add bulk export",
        "requirement_ids": [REQ_A, REQ_B],
        "malformed_ids": [],
        "unrecognized": False,
    }
    candidate.update(overrides)
    return candidate


class ParseChecklistItemsTests(unittest.TestCase):
    def test_extracts_an_em_dash_separated_item(self) -> None:
        items = checker.parse_checklist_items(_checklist_body(dash="—"))
        self.assertEqual(
            items,
            [
                {
                    "ask_id": "ASK-2",
                    "ask_text": "Add bulk export",
                    "requirement_ids": [REQ_A, REQ_B],
                    "malformed_ids": [],
                    "unrecognized": False,
                }
            ],
        )

    def test_extracts_a_hyphen_separated_item(self) -> None:
        items = checker.parse_checklist_items(_checklist_body(dash="--"))
        self.assertEqual(items[0]["requirement_ids"], [REQ_A, REQ_B])

    def test_extracts_a_hyphen_run_separator(self) -> None:
        items = checker.parse_checklist_items(_checklist_body(dash="---"))
        self.assertEqual(items[0]["requirement_ids"], [REQ_A, REQ_B])

    def test_singular_requirement_marker_is_accepted(self) -> None:
        items = checker.parse_checklist_items(_checklist_body(keyword="requirement"))
        self.assertEqual(items[0]["requirement_ids"], [REQ_A, REQ_B])

    def test_checked_box_item_is_also_extracted(self) -> None:
        body = _checklist_body().replace("[ ]", "[x]")
        self.assertEqual(len(checker.parse_checklist_items(body)), 1)

    def test_comma_and_space_separated_ids(self) -> None:
        items = checker.parse_checklist_items(_checklist_body(ids=f"{REQ_A},{REQ_B}"))
        self.assertEqual(items[0]["requirement_ids"], [REQ_A, REQ_B])
        items = checker.parse_checklist_items(
            _checklist_body(ids=f"{REQ_A} ,  {REQ_B}")
        )
        self.assertEqual(items[0]["requirement_ids"], [REQ_A, REQ_B])

    def test_whitespace_separated_ids(self) -> None:
        items = checker.parse_checklist_items(_checklist_body(ids=f"{REQ_A}  {REQ_B}"))
        self.assertEqual(items[0]["requirement_ids"], [REQ_A, REQ_B])

    def test_duplicate_ids_are_preserved(self) -> None:
        items = checker.parse_checklist_items(
            _checklist_body(ids=f"{REQ_A},{REQ_A},{REQ_B}")
        )
        self.assertEqual(items[0]["requirement_ids"], [REQ_A, REQ_A, REQ_B])

    def test_tokens_are_upper_cased(self) -> None:
        items = checker.parse_checklist_items(_checklist_body(ids="req-coord-00022"))
        self.assertEqual(items[0]["requirement_ids"], [REQ_A])
        self.assertEqual(items[0]["malformed_ids"], [])

    def test_mixed_valid_and_malformed_tokens(self) -> None:
        items = checker.parse_checklist_items(
            _checklist_body(ids=f"{REQ_A}, not-a-req-id")
        )
        self.assertEqual(items[0]["requirement_ids"], [REQ_A, "NOT-A-REQ-ID"])
        self.assertEqual(items[0]["malformed_ids"], ["NOT-A-REQ-ID"])

    def test_empty_id_list_still_yields_an_item(self) -> None:
        items = checker.parse_checklist_items(_checklist_body(ids=",,,"))
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["requirement_ids"], [])
        self.assertEqual(items[0]["malformed_ids"], [])

    def test_exclusion_form_line_is_not_matched(self) -> None:
        body = (
            "- [ ] ASK-3: Support bulk import — exclusion: "
            "https://github.com/o/r/pull/12#issuecomment-4567\n"
        )
        self.assertEqual(checker.parse_checklist_items(body), [])

    def test_requirement_items_and_exclusion_items_coexist(self) -> None:
        body = (
            _checklist_body(ask_id="ASK-2", source_issue=99)
            + "- [ ] ASK-3: Support bulk import — exclusion: "
            "https://github.com/o/r/pull/12#issuecomment-4567\n"
        )
        requirement_items = checker.parse_checklist_items(body)
        exclusion_items = exclusion_checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in requirement_items], ["ASK-2"])
        self.assertEqual([item["ask_id"] for item in exclusion_items], ["ASK-3"])

    def test_no_checklist_items_in_plain_prose(self) -> None:
        self.assertEqual(checker.parse_checklist_items("Just a description."), [])

    def test_empty_body(self) -> None:
        self.assertEqual(checker.parse_checklist_items(""), [])
        self.assertEqual(checker.parse_checklist_items(None), [])


class RequirementIdPatternUsedTests(unittest.TestCase):
    def test_reexport_pattern_matches_spec_shape(self) -> None:
        self.assertTrue(REQUIREMENT_ID_PATTERN.match(REQ_A))
        self.assertFalse(REQUIREMENT_ID_PATTERN.match("REQ-COORD-0002"))


class ParseSourceIssueReusedTests(unittest.TestCase):
    def test_parse_source_issue_is_the_exclusion_modules(self) -> None:
        self.assertIs(checker.parse_source_issue, exclusion_checker.parse_source_issue)


class DiscoverCandidatesTests(unittest.TestCase):
    def test_discovers_one_candidate_per_item_with_source_issue(self) -> None:
        pull_requests = [{"number": 12, "body": _checklist_body()}]
        candidates = checker.discover_candidates(pull_requests)
        self.assertEqual(len(candidates), 1)
        candidate = candidates[0]
        self.assertEqual(candidate["pull_request"], 12)
        self.assertEqual(candidate["source_issue"], 99)
        self.assertEqual(candidate["ask_id"], "ASK-2")
        self.assertEqual(candidate["requirement_ids"], [REQ_A, REQ_B])
        self.assertEqual(candidate["malformed_ids"], [])

    def test_discovers_items_from_a_merged_pull_request(self) -> None:
        pull_requests = [
            {"number": 12, "body": "No checklist here."},
            {"number": 34, "body": _checklist_body(source_issue=77)},
        ]
        candidates = checker.discover_candidates(pull_requests)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["pull_request"], 34)
        self.assertEqual(candidates[0]["source_issue"], 77)

    def test_discovers_related_to_source_issue(self) -> None:
        body = _checklist_body(source_issue=None).replace(
            "## Summary", "Related to #55\n\n## Summary"
        )
        candidates = checker.discover_candidates([{"number": 12, "body": body}])
        self.assertEqual(candidates[0]["source_issue"], 55)

    def test_item_with_no_ids_is_still_discovered(self) -> None:
        candidates = checker.discover_candidates(
            [{"number": 12, "body": _checklist_body(ids=",,,")}]
        )
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["requirement_ids"], [])

    def test_no_pull_requests_yields_no_candidates(self) -> None:
        self.assertEqual(checker.discover_candidates([]), [])


class OpenPrClaimTests(unittest.TestCase):
    def test_open_pr_candidates_are_never_verified(self) -> None:
        body = f"- [ ] ASK-2: x — requirements: {REQ_A}\n"
        candidates = checker.discover_candidates(
            [{"number": 7, "body": body}], open_pr=True
        )
        self.assertTrue(all(c.get("open_pr") for c in candidates))
        verified, unverified = checker.verify_candidates(
            candidates, _complete_report(passing=(REQ_A,))
        )
        self.assertEqual(verified, [])
        self.assertEqual(len(unverified), 1)
        self.assertIn("open pull request", unverified[0]["reason"])

    def test_open_pr_unmapped_ask_is_preserved_as_unverified(self) -> None:
        body = "- [ ] ASK-9: Approved but unmapped\n"
        candidates = checker.discover_candidates(
            [{"number": 7, "body": body}], open_pr=True
        )
        verified, unverified = checker.verify_candidates(candidates, _complete_report())
        self.assertEqual(verified, [])
        self.assertEqual([u["ask_id"] for u in unverified], ["ASK-9"])

    def test_merged_candidates_are_unaffected_by_open_pr_flag(self) -> None:
        body = f"- [ ] ASK-2: x — requirements: {REQ_A}\n"
        candidates = checker.discover_candidates([{"number": 7, "body": body}])
        self.assertTrue(all("open_pr" not in c for c in candidates))
        verified, unverified = checker.verify_candidates(
            candidates, _complete_report(passing=(REQ_A,))
        )
        self.assertEqual(len(verified), 1)
        self.assertEqual(unverified, [])


class VerifyCandidatesTests(unittest.TestCase):
    def test_complete_report_with_all_passing_is_verified(self) -> None:
        verified, unverified = checker.verify_candidates(
            [_candidate()], _complete_report()
        )
        self.assertEqual(len(verified), 1)
        self.assertEqual(unverified, [])
        entry = verified[0]
        self.assertEqual(entry["kind"], "requirements")
        self.assertEqual(entry["requirements"], [REQ_A, REQ_B])
        self.assertIs(entry["verified"], True)
        self.assertEqual(entry["reason"], "")

    def test_one_failing_requirement_means_unverified(self) -> None:
        report = _complete_report(passing=(REQ_A,))
        verified, unverified = checker.verify_candidates([_candidate()], report)
        self.assertEqual(verified, [])
        self.assertEqual(len(unverified), 1)
        self.assertIn(REQ_B, unverified[0]["reason"])
        self.assertIn("not passing", unverified[0]["reason"])

    def test_incomplete_report_means_everything_unverified(self) -> None:
        for report, reason in (
            (
                {"status": "incomplete"},
                "evidence report is not complete; unknown cannot support closure",
            ),
            (None, "evidence report could not be read; unknown cannot support closure"),
            ({}, "evidence report is not complete; unknown cannot support closure"),
            (
                "not a dict",
                "evidence report could not be read; unknown cannot support closure",
            ),
            (
                {"status": "unknown"},
                "evidence report is not complete; unknown cannot support closure",
            ),
        ):
            with self.subTest(report=report):
                verified, unverified = checker.verify_candidates([_candidate()], report)
                self.assertEqual(verified, [])
                self.assertEqual(len(unverified), 1)
                self.assertEqual(unverified[0]["reason"], reason)

    def test_unknown_but_well_formed_id_means_unverified(self) -> None:
        report = _complete_report(passing=(REQ_A,))
        candidate = _candidate(requirement_ids=[REQ_A, REQ_UNKNOWN])
        verified, unverified = checker.verify_candidates([candidate], report)
        self.assertEqual(verified, [])
        self.assertIn(REQ_UNKNOWN, unverified[0]["reason"])

    def test_malformed_token_means_unverified(self) -> None:
        candidate = _candidate(
            requirement_ids=[REQ_A, "NOT-A-REQ-ID"], malformed_ids=["NOT-A-REQ-ID"]
        )
        verified, unverified = checker.verify_candidates(
            [candidate], _complete_report(passing=(REQ_A, REQ_B))
        )
        self.assertEqual(verified, [])
        self.assertIn("NOT-A-REQ-ID", unverified[0]["reason"])

    def test_no_requirement_ids_means_unverified(self) -> None:
        candidate = _candidate(requirement_ids=[], malformed_ids=[])
        verified, unverified = checker.verify_candidates(
            [candidate], _complete_report()
        )
        self.assertEqual(verified, [])
        self.assertEqual(unverified[0]["reason"], "no requirement IDs named")

    def test_empty_requirements_list_in_a_complete_report_fails_closed(self) -> None:
        report = {"status": "complete", "requirements": []}
        verified, unverified = checker.verify_candidates([_candidate()], report)
        self.assertEqual(verified, [])
        self.assertIn(REQ_A, unverified[0]["reason"])

    def test_inventory_entries_carry_verified_flags(self) -> None:
        report = _complete_report(passing=(REQ_A, REQ_B))
        verified, unverified = checker.verify_candidates(
            [_candidate(), _candidate(ask_id="ASK-9", requirement_ids=[REQ_UNKNOWN])],
            report,
        )
        self.assertEqual(len(verified), 1)
        self.assertEqual(len(unverified), 1)
        self.assertIs(verified[0]["verified"], True)
        self.assertIs(unverified[0]["verified"], False)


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
        self.assertEqual(candidates[0]["ask_id"], "ASK-2")

    def test_verify_mode_writes_verified_inventory_and_rejected_outputs(self) -> None:
        candidates_file = self.tmp / "candidates.json"
        candidates_file.write_text(
            json.dumps(
                [
                    _candidate(),
                    _candidate(ask_id="ASK-9", requirement_ids=[REQ_UNKNOWN]),
                ]
            ),
            encoding="utf-8",
        )
        report_file = self.tmp / "evidence-report.json"
        report_file.write_text(json.dumps(_complete_report()), encoding="utf-8")
        out_file = self.tmp / "verified.json"
        inventory_file = self.tmp / "inventory.json"
        rejected_file = self.tmp / "rejected.json"
        result = self._run(
            "verify",
            str(candidates_file),
            "--evidence-report",
            str(report_file),
            "--out",
            str(out_file),
            "--inventory-out",
            str(inventory_file),
            "--rejected-out",
            str(rejected_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        verified = json.loads(out_file.read_text(encoding="utf-8"))
        inventory = json.loads(inventory_file.read_text(encoding="utf-8"))
        rejected = json.loads(rejected_file.read_text(encoding="utf-8"))
        self.assertEqual([entry["ask_id"] for entry in verified], ["ASK-2"])
        self.assertEqual(len(inventory), 2)
        self.assertEqual(
            sorted(entry["verified"] for entry in inventory), [False, True]
        )
        self.assertEqual([entry["ask_id"] for entry in rejected], ["ASK-9"])

    def test_verify_mode_with_unreadable_report_fails_closed(self) -> None:
        candidates_file = self.tmp / "candidates.json"
        candidates_file.write_text(json.dumps([_candidate()]), encoding="utf-8")
        missing_report = self.tmp / "missing.json"
        out_file = self.tmp / "verified.json"
        inventory_file = self.tmp / "inventory.json"
        rejected_file = self.tmp / "rejected.json"
        result = self._run(
            "verify",
            str(candidates_file),
            "--evidence-report",
            str(missing_report),
            "--out",
            str(out_file),
            "--inventory-out",
            str(inventory_file),
            "--rejected-out",
            str(rejected_file),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        verified = json.loads(out_file.read_text(encoding="utf-8"))
        inventory = json.loads(inventory_file.read_text(encoding="utf-8"))
        self.assertEqual(verified, [])
        self.assertEqual(len(inventory), 1)
        self.assertIs(inventory[0]["verified"], False)


class UnrecognizedAskTests(unittest.TestCase):
    def test_bare_ask_line_is_unrecognized(self) -> None:
        body = "- [ ] ASK-3: Support bulk import\n\nCloses #99\n"
        items = checker.parse_checklist_items(body)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["ask_id"], "ASK-3")
        self.assertTrue(items[0]["unrecognized"])
        self.assertEqual(items[0]["requirement_ids"], [])

    def test_exclusion_line_is_not_duplicated_as_unrecognized(self) -> None:
        # Build a real exclusion line with the sibling convention.
        body = (
            "- [ ] ASK-3: Support bulk import — "
            "exclusion: https://github.com/o/r/pull/12#issuecomment-4567\n\n"
            "Closes #99\n"
        )
        items = checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in items], [])

    def test_unrecognized_ask_is_never_verified(self) -> None:
        candidate = _candidate(requirement_ids=[], unrecognized=True)
        verified, unverified = checker.verify_candidates(
            [candidate], _complete_report()
        )
        self.assertEqual(verified, [])
        self.assertEqual(
            unverified[0]["reason"], "ask names neither requirements nor an exclusion"
        )

    def test_mixed_recognized_and_unrecognized_items(self) -> None:
        body = (
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
            "- [ ] ASK-3: Support bulk import\n\nCloses #99\n"
        )
        items = checker.parse_checklist_items(body)
        kinds = {item["ask_id"]: item["unrecognized"] for item in items}
        self.assertEqual(kinds, {"ASK-2": False, "ASK-3": True})

    def test_unmapped_duplicate_ask_id_line_is_unrecognized(self) -> None:
        # Regression: a mapped line must not hide an unmapped checklist line
        # that reuses the same ask ID.
        body = (
            "- [ ] ASK-1: Export — requirements: REQ-COORD-00022\n"
            "- [ ] ASK-1: Import\n\nCloses #99\n"
        )
        items = checker.parse_checklist_items(body)
        self.assertEqual(len(items), 2)
        mapped = [item for item in items if not item["unrecognized"]]
        unmapped = [item for item in items if item["unrecognized"]]
        self.assertEqual([item["ask_id"] for item in mapped], ["ASK-1"])
        self.assertEqual([item["ask_id"] for item in unmapped], ["ASK-1"])

    def test_unseparated_requirements_marker_does_not_hang(self) -> None:
        # Regression: a rejected marker at the end of the line must not be
        # found again by the backward scan (previously non-terminating).
        body = "- [ ] ASK-2: bare text requirements: REQ-COORD-00022\n"
        items = checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in items], ["ASK-2"])
        self.assertTrue(items[0]["unrecognized"])

    def test_unmapped_duplicate_of_exclusion_ask_id_is_unrecognized(self) -> None:
        # Regression: an exclusion-mapped line must hide only its own line,
        # not an unmapped checklist line that reuses the same ask ID.
        body = (
            "- [ ] ASK-1: Export — exclusion: "
            "https://github.com/o/r/pull/12#issuecomment-4567\n"
            "- [ ] ASK-1: Import\n\nCloses #99\n"
        )
        items = checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in items], ["ASK-1"])
        self.assertTrue(items[0]["unrecognized"])

    def test_exclusion_consumed_line_produces_no_requirements_entry(self) -> None:
        # A double-marker line (requirements marker followed by an
        # exclusion marker) yields only the exclusion claim; the exclusion
        # verdict governs the ask.
        body = (
            "- [ ] ASK-3: Document — requirements: syntax — exclusion: "
            "https://github.com/o/r/pull/12#issuecomment-4567\n"
        )
        self.assertEqual(checker.parse_checklist_items(body), [])

    def test_token_with_disallowed_characters_is_malformed_not_unrecognized(
        self,
    ) -> None:
        # Tokens outside the requirement-ID shape are diagnosed as malformed
        # and fail verification loudly, per the documented contract.
        body = "- [ ] ASK-2: x — requirements: REQ-COORD-00022_typo\n"
        items = checker.parse_checklist_items(body)
        self.assertEqual(len(items), 1)
        self.assertFalse(items[0]["unrecognized"])
        self.assertEqual(items[0]["malformed_ids"], ["REQ-COORD-00022_TYPO"])


class TrailingProseTests(unittest.TestCase):
    def test_prose_after_ask_line_is_not_absorbed_into_ids(self) -> None:
        body = (
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
            "Thanks for reviewing\n\nCloses #99\n"
        )
        items = checker.parse_checklist_items(body)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["requirement_ids"], ["REQ-COORD-00022"])
        self.assertEqual(items[0]["malformed_ids"], [])

    def test_hyphenated_prose_line_after_ask_line_is_not_absorbed(self) -> None:
        body = (
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\n"
            "- Note\n\nCloses #99\n"
        )
        items = checker.parse_checklist_items(body)
        self.assertEqual(items[0]["requirement_ids"], ["REQ-COORD-00022"])

    def test_crlf_line_ending_still_matches(self) -> None:
        body = (
            "- [ ] ASK-2: Add bulk export — requirements: REQ-COORD-00022\r\nThanks\r\n"
        )
        items = checker.parse_checklist_items(body)
        self.assertEqual(items[0]["requirement_ids"], ["REQ-COORD-00022"])

    def test_whitespace_and_comma_separated_ids_still_match(self) -> None:
        body = "- [ ] ASK-2: x — requirements: REQ-COORD-00022,REQ-COORD-00023\n"
        ids = checker.parse_checklist_items(body)[0]["requirement_ids"]
        self.assertEqual(ids, ["REQ-COORD-00022", "REQ-COORD-00023"])
        body = "- [ ] ASK-2: x — requirements: REQ-COORD-00022 REQ-COORD-00023\n"
        ids = checker.parse_checklist_items(body)[0]["requirement_ids"]
        self.assertEqual(ids, ["REQ-COORD-00022", "REQ-COORD-00023"])


class ScannerParityTests(unittest.TestCase):
    """Unicode whitespace, indentation, and blockquoting are accepted."""

    def test_unicode_whitespace_gaps_discover_the_ask(self) -> None:
        for gap in ("\u00a0", "\x0b", "\x0c", "\u2028", "\u202f"):
            with self.subTest(gap=repr(gap)):
                body = (
                    f"-{gap}[ ] ASK-1: x — requirements: REQ-COORD-00022\n\nCloses #1\n"
                )
                items = checker.parse_checklist_items(body)
                self.assertEqual([item["ask_id"] for item in items], ["ASK-1"])

    def test_indented_task_line_is_discovered(self) -> None:
        body = "  - [ ] ASK-1: x — requirements: REQ-COORD-00022\n\nCloses #1\n"
        items = checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in items], ["ASK-1"])

    def test_blockquoted_task_line_is_discovered(self) -> None:
        body = "> - [ ] ASK-1: x — requirements: REQ-COORD-00022\n\nCloses #1\n"
        items = checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in items], ["ASK-1"])

    def test_nested_blockquoted_task_line_is_discovered(self) -> None:
        body = "> > - [ ] ASK-1: x — requirements: REQ-COORD-00022\n\nCloses #1\n"
        items = checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in items], ["ASK-1"])

    def test_indented_unrecognized_ask_is_visible(self) -> None:
        body = "    - [ ] ASK-2: bare ask\n\nCloses #1\n"
        items = checker.parse_checklist_items(body)
        self.assertEqual([item["ask_id"] for item in items], ["ASK-2"])
        self.assertTrue(items[0]["unrecognized"])

    def test_dash_run_without_marker_falls_back_to_unrecognized(self) -> None:
        body = "- [ ] ASK-1: " + "—" * 2000 + "\n"
        items = checker.parse_checklist_items(body)
        self.assertEqual(len(items), 1)
        self.assertTrue(items[0]["unrecognized"])
        self.assertEqual(items[0]["requirement_ids"], [])


if __name__ == "__main__":
    unittest.main()


class PostMergeEditTests(unittest.TestCase):
    def test_post_merge_edit_rejects_the_claim(self) -> None:
        candidate = _candidate(post_merge_edit=True)
        verified, unverified = checker.verify_candidates(
            [candidate], _complete_report()
        )
        self.assertEqual(verified, [])
        self.assertEqual(
            unverified[0]["reason"],
            "pull request body was edited after merge; the claims are not authorized",
        )

    def test_discovery_carries_the_flag_through(self) -> None:
        body = "- [ ] ASK-2: x — requirements: REQ-COORD-00022\n\nCloses #42\n"
        candidates = checker.discover_candidates(
            [{"number": 7, "body": body, "post_merge_edit": True}]
        )
        self.assertEqual(candidates[0]["post_merge_edit"], True)
        plain = checker.discover_candidates([{"number": 7, "body": body}])
        self.assertFalse(plain[0].get("post_merge_edit", False))
