"""Tests for `scripts/parse_managed_issue_scope.py` (issue #370)."""

from __future__ import annotations

import unittest

if __package__:
    from scripts import coordinator_mutations as mutations
    from scripts import parse_managed_issue_scope as scope
else:
    import coordinator_mutations as mutations
    import parse_managed_issue_scope as scope


class ParseScopeTests(unittest.TestCase):
    def test_none_body_yields_missing_body_status(self) -> None:
        self.assertEqual(
            scope.parse_scope(None),
            {
                "requirements": [],
                "dependencies": [],
                "status": scope.SCOPE_STATUS_MISSING_BODY,
            },
        )

    def test_empty_body_yields_missing_body_status(self) -> None:
        self.assertEqual(
            scope.parse_scope(""),
            {
                "requirements": [],
                "dependencies": [],
                "status": scope.SCOPE_STATUS_MISSING_BODY,
            },
        )

    def test_parses_requirements_and_dependencies(self) -> None:
        body = (
            "Intent: do the thing\n"
            "Requirements: REQ-API-00001, REQ-API-00002\n"
            "Dependencies: #123, #456\n"
            "Evidence links: none\n"
        )
        self.assertEqual(
            scope.parse_scope(body),
            {
                "requirements": ["REQ-API-00001", "REQ-API-00002"],
                "dependencies": [123, 456],
                "status": scope.SCOPE_STATUS_OK,
            },
        )

    def test_dependencies_none_yields_empty_list(self) -> None:
        body = "Intent: x\nRequirements: REQ-AAA-00001\nDependencies: none\n"
        self.assertEqual(scope.parse_scope(body)["dependencies"], [])

    def test_dependencies_none_case_insensitive(self) -> None:
        body = "Requirements: REQ-AAA-00001\nDependencies: None\n"
        self.assertEqual(scope.parse_scope(body)["dependencies"], [])

    def test_missing_lines_yield_empty_lists(self) -> None:
        body = "Just some prose with no scope lines.\n"
        self.assertEqual(
            scope.parse_scope(body),
            {
                "requirements": [],
                "dependencies": [],
                "status": scope.SCOPE_STATUS_MISSING_REQUIREMENTS,
            },
        )

    def test_duplicate_requirements_are_deduplicated_preserving_order(self) -> None:
        body = "Requirements: REQ-AAA-00001, REQ-BBB-00001, REQ-AAA-00001\nDependencies: none\n"
        self.assertEqual(
            scope.parse_scope(body)["requirements"], ["REQ-AAA-00001", "REQ-BBB-00001"]
        )

    def test_duplicate_dependencies_are_deduplicated_preserving_order(self) -> None:
        body = "Requirements: REQ-AAA-00001\nDependencies: #1, #2, #1\n"
        self.assertEqual(scope.parse_scope(body)["dependencies"], [1, 2])

    def test_round_trips_with_issue_body_renderer(self) -> None:
        entry = {
            "intent": "Cover a gap",
            "requirements": ["REQ-API-00003", "REQ-API-00004"],
            "dependencies": [456, 789],
            "evidence_links": ["https://example/report"],
            "rationale": "grounded",
        }
        rendered = mutations._issue_body(entry)
        parsed = scope.parse_scope(rendered)
        self.assertEqual(parsed["requirements"], entry["requirements"])
        self.assertEqual(parsed["dependencies"], entry["dependencies"])

    def test_round_trips_empty_requirements_and_dependencies(self) -> None:
        entry = {
            "intent": "No scope yet",
            "requirements": [],
            "dependencies": [],
            "evidence_links": [],
            "rationale": "grounded",
        }
        rendered = mutations._issue_body(entry)
        parsed = scope.parse_scope(rendered)
        self.assertEqual(
            parsed,
            {
                "requirements": [],
                "dependencies": [],
                "status": scope.SCOPE_STATUS_MISSING_REQUIREMENTS,
            },
        )

    def test_extra_whitespace_is_stripped(self) -> None:
        body = "Requirements:   REQ-AAA-00001 ,  REQ-BBB-00001  \nDependencies:  #1 , #2 \n"
        self.assertEqual(
            scope.parse_scope(body),
            {
                "requirements": ["REQ-AAA-00001", "REQ-BBB-00001"],
                "dependencies": [1, 2],
                "status": scope.SCOPE_STATUS_OK,
            },
        )

    def test_requirements_line_without_a_colon_is_missing_requirements(self) -> None:
        body = "Intent: x\nRequirements REQ-AAA-00001\nDependencies: none\n"
        self.assertEqual(
            scope.parse_scope(body)["status"], scope.SCOPE_STATUS_MISSING_REQUIREMENTS
        )

    def test_requirements_line_with_no_ids_is_missing_requirements(self) -> None:
        body = "Requirements: \nDependencies: none\n"
        self.assertEqual(
            scope.parse_scope(body)["status"], scope.SCOPE_STATUS_MISSING_REQUIREMENTS
        )

    def test_requirement_id_outside_the_pattern_is_invalid(self) -> None:
        body = "Requirements: REQ-AAA-00001, not-an-id\nDependencies: none\n"
        parsed = scope.parse_scope(body)
        self.assertEqual(parsed["status"], scope.SCOPE_STATUS_INVALID_REQUIREMENTS)
        self.assertEqual(parsed["requirements"], [])

    def test_injection_shaped_requirement_is_rejected_and_stays_data(self) -> None:
        # The text must remain inert data: never a shell command, never a
        # claimed requirement. The parser reports the scope unverifiable.
        body = "Requirements: REQ-A; touch /tmp/opencode/PWNED846\n"
        parsed = scope.parse_scope(body)
        self.assertEqual(parsed["status"], scope.SCOPE_STATUS_INVALID_REQUIREMENTS)
        self.assertEqual(parsed["requirements"], [])

    def test_dependencies_are_parsed_even_when_requirements_are_invalid(self) -> None:
        body = "Requirements: bogus\nDependencies: #41, #42\n"
        parsed = scope.parse_scope(body)
        self.assertEqual(parsed["status"], scope.SCOPE_STATUS_INVALID_REQUIREMENTS)
        self.assertEqual(parsed["dependencies"], [41, 42])


if __name__ == "__main__":
    unittest.main()
