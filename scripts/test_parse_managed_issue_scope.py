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
    def test_none_body_yields_empty_scope(self) -> None:
        self.assertEqual(
            scope.parse_scope(None), {"requirements": [], "dependencies": []}
        )

    def test_empty_body_yields_empty_scope(self) -> None:
        self.assertEqual(
            scope.parse_scope(""), {"requirements": [], "dependencies": []}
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
            },
        )

    def test_dependencies_none_yields_empty_list(self) -> None:
        body = "Intent: x\nRequirements: REQ-A\nDependencies: none\n"
        self.assertEqual(scope.parse_scope(body)["dependencies"], [])

    def test_dependencies_none_case_insensitive(self) -> None:
        body = "Requirements: REQ-A\nDependencies: None\n"
        self.assertEqual(scope.parse_scope(body)["dependencies"], [])

    def test_missing_lines_yield_empty_lists(self) -> None:
        body = "Just some prose with no scope lines.\n"
        self.assertEqual(
            scope.parse_scope(body), {"requirements": [], "dependencies": []}
        )

    def test_duplicate_requirements_are_deduplicated_preserving_order(self) -> None:
        body = "Requirements: REQ-A, REQ-B, REQ-A\nDependencies: none\n"
        self.assertEqual(scope.parse_scope(body)["requirements"], ["REQ-A", "REQ-B"])

    def test_duplicate_dependencies_are_deduplicated_preserving_order(self) -> None:
        body = "Requirements: REQ-A\nDependencies: #1, #2, #1\n"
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
        self.assertEqual(parsed, {"requirements": [], "dependencies": []})

    def test_extra_whitespace_is_stripped(self) -> None:
        body = "Requirements:   REQ-A ,  REQ-B  \nDependencies:  #1 , #2 \n"
        self.assertEqual(
            scope.parse_scope(body),
            {"requirements": ["REQ-A", "REQ-B"], "dependencies": [1, 2]},
        )


if __name__ == "__main__":
    unittest.main()
