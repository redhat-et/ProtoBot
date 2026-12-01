#!/usr/bin/env python3
"""Unit tests for scripts/markdown_fence.py."""

from __future__ import annotations

import unittest

if __package__:
    from scripts import markdown_fence
else:
    import markdown_fence


class FenceOpenerTests(unittest.TestCase):
    def test_backtick_fence_is_recognized(self) -> None:
        """A plain triple-backtick line opens a fence."""
        self.assertEqual(("`", 3), markdown_fence.fence_opener("```"))

    def test_tilde_fence_is_recognized(self) -> None:
        """A plain triple-tilde line opens a fence."""
        self.assertEqual(("~", 3), markdown_fence.fence_opener("~~~"))

    def test_longer_fence_run_is_recognized(self) -> None:
        """A run longer than three delimiters still opens a fence."""
        self.assertEqual(("`", 4), markdown_fence.fence_opener("````"))

    def test_indented_fence_up_to_three_spaces_opens(self) -> None:
        """Up to three leading spaces still open a fence (CommonMark)."""
        for indent in ("", " ", "  ", "   "):
            with self.subTest(indent=indent):
                self.assertEqual(("`", 3), markdown_fence.fence_opener(f"{indent}```"))

    def test_four_space_indent_does_not_open_a_fence(self) -> None:
        """Four or more leading spaces is an indented code block, not a fence."""
        self.assertIsNone(markdown_fence.fence_opener("    ```"))

    def test_fence_with_info_string_opens(self) -> None:
        """A fence line may carry an info string (e.g. a language tag)."""
        self.assertEqual(("`", 3), markdown_fence.fence_opener("```sh"))

    def test_backtick_in_backtick_info_string_does_not_open_a_fence(self) -> None:
        """A backtick elsewhere on a backtick-fence line disqualifies it."""
        self.assertIsNone(markdown_fence.fence_opener("```sh `inline` text"))

    def test_tilde_fence_may_contain_backticks_in_info_string(self) -> None:
        """A tilde fence's info string may contain backticks."""
        self.assertEqual(("~", 3), markdown_fence.fence_opener("~~~sh `inline`"))

    def test_non_fence_line_returns_none(self) -> None:
        """An ordinary line does not open a fence."""
        self.assertIsNone(markdown_fence.fence_opener("# Heading"))

    def test_two_backticks_do_not_open_a_fence(self) -> None:
        """Fewer than three delimiters do not open a fence."""
        self.assertIsNone(markdown_fence.fence_opener("``"))


class ClosesFenceTests(unittest.TestCase):
    def test_matching_run_closes_fence(self) -> None:
        """A same-length run of the same character closes the fence."""
        self.assertTrue(markdown_fence.closes_fence("```", "`", 3))

    def test_longer_run_closes_fence(self) -> None:
        """A longer closing run than the opener still closes the fence."""
        self.assertTrue(markdown_fence.closes_fence("````", "`", 3))

    def test_shorter_run_does_not_close_fence(self) -> None:
        """A shorter closing run than the opener does not close the fence."""
        self.assertFalse(markdown_fence.closes_fence("```", "`", 4))

    def test_mixed_character_does_not_close_fence(self) -> None:
        """A tilde run does not close a backtick fence."""
        self.assertFalse(markdown_fence.closes_fence("~~~", "`", 3))

    def test_info_text_on_closing_line_does_not_close_fence(self) -> None:
        """A closing line with trailing info text does not close the fence."""
        self.assertFalse(markdown_fence.closes_fence("```sh", "`", 3))

    def test_trailing_whitespace_still_closes_fence(self) -> None:
        """Trailing spaces and tabs on the closing line are not info text."""
        self.assertTrue(markdown_fence.closes_fence("```  \t", "`", 3))

    def test_non_breaking_space_is_info_text(self) -> None:
        """A non-breaking space after the fence counts as info text."""
        self.assertFalse(markdown_fence.closes_fence("```\u00a0", "`", 3))

    def test_non_fence_line_does_not_close_fence(self) -> None:
        """An ordinary line never closes a fence."""
        self.assertFalse(markdown_fence.closes_fence("plain text", "`", 3))


class FencedCodeMaskTests(unittest.TestCase):
    def test_lines_outside_any_fence_are_unmasked(self) -> None:
        """Lines with no fence at all are all False."""
        lines = ["# Title", "", "body"]
        self.assertEqual([False, False, False], markdown_fence.fenced_code_mask(lines))

    def test_fence_delimiters_and_contents_are_masked(self) -> None:
        """The opening and closing delimiter lines are masked, as is the body."""
        lines = ["before", "```", "# not a heading", "```", "after"]
        self.assertEqual(
            [False, True, True, True, False],
            markdown_fence.fenced_code_mask(lines),
        )

    def test_tilde_fence_is_masked(self) -> None:
        """A tilde-delimited fence masks its contents like a backtick fence."""
        lines = ["before", "~~~", "# not a heading", "~~~", "after"]
        self.assertEqual(
            [False, True, True, True, False],
            markdown_fence.fenced_code_mask(lines),
        )

    def test_unterminated_fence_masks_to_end_of_document(self) -> None:
        """A fence with no closing delimiter masks every remaining line."""
        lines = ["before", "```", "one", "two"]
        self.assertEqual(
            [False, True, True, True],
            markdown_fence.fenced_code_mask(lines),
        )

    def test_shorter_fence_inside_longer_fence_does_not_close_it(self) -> None:
        """A three-backtick line inside a four-backtick fence stays masked."""
        lines = ["````", "```", "content", "````"]
        self.assertEqual(
            [True, True, True, True],
            markdown_fence.fenced_code_mask(lines),
        )

    def test_indented_opening_fence_is_masked(self) -> None:
        """A fence indented by one to three spaces still opens masking."""
        lines = ["   ```", "  # hidden", "   ```", "visible"]
        self.assertEqual(
            [True, True, True, False],
            markdown_fence.fenced_code_mask(lines),
        )

    def test_consecutive_fences_mask_independently(self) -> None:
        """A second fence after a closed one masks its own contents only."""
        lines = ["```", "a", "```", "between", "```", "b", "```"]
        self.assertEqual(
            [True, True, True, False, True, True, True],
            markdown_fence.fenced_code_mask(lines),
        )


if __name__ == "__main__":
    unittest.main()
