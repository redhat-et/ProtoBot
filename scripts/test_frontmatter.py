from __future__ import annotations

import unittest

if __package__:
    from scripts import frontmatter
else:
    import frontmatter


class SplitFrontmatterTests(unittest.TestCase):
    def test_returns_frontmatter_and_body(self) -> None:
        text = "---\nname: x\ndescription: y\n---\n# Body\n\nMore text.\n"
        result = frontmatter.split_frontmatter(text)
        self.assertIsNotNone(result)
        frontmatter_text, body_text = result
        self.assertEqual("name: x\ndescription: y\n", frontmatter_text)
        self.assertEqual("# Body\n\nMore text.\n", body_text)

    def test_trailing_whitespace_on_delimiter_lines_is_tolerated(self) -> None:
        text = "---  \nname: x\n---\t\nbody\n"
        result = frontmatter.split_frontmatter(text)
        self.assertIsNotNone(result)
        self.assertEqual("name: x\n", result[0])
        self.assertEqual("body\n", result[1])

    def test_empty_frontmatter_block_is_allowed(self) -> None:
        text = "---\n---\nbody\n"
        result = frontmatter.split_frontmatter(text)
        self.assertEqual(("", "body\n"), result)

    def test_missing_opening_delimiter_returns_none(self) -> None:
        text = "# Heading\n---\nname: x\n---\nbody\n"
        self.assertIsNone(frontmatter.split_frontmatter(text))

    def test_missing_closing_delimiter_returns_none(self) -> None:
        text = "---\nname: x\ndescription: y\n"
        self.assertIsNone(frontmatter.split_frontmatter(text))

    def test_empty_document_returns_none(self) -> None:
        self.assertIsNone(frontmatter.split_frontmatter(""))

    def test_a_delimiter_like_line_with_extra_dashes_does_not_open(self) -> None:
        # Four dashes is not the three-dash delimiter; this document has no
        # opening delimiter at all.
        text = "----\nname: x\n---\nbody\n"
        self.assertIsNone(frontmatter.split_frontmatter(text))

    def test_first_closing_delimiter_wins(self) -> None:
        # A body line that happens to read "---" after the real closing
        # delimiter must not be mistaken for part of the frontmatter block.
        text = "---\nname: x\n---\nbody\n---\nmore body\n"
        result = frontmatter.split_frontmatter(text)
        self.assertEqual("name: x\n", result[0])
        self.assertEqual("body\n---\nmore body\n", result[1])

    def test_crlf_frontmatter_extraction(self) -> None:
        text = (
            "---\r\nname: test\r\ndescription: demo\r\n---\r\n# Body\r\n\r\nContent\r\n"
        )
        result = frontmatter.split_frontmatter(text)
        self.assertIsNotNone(result)
        self.assertEqual("name: test\r\ndescription: demo\r\n", result[0])
        self.assertEqual("# Body\r\n\r\nContent\r\n", result[1])

    def test_mixed_line_endings_extraction(self) -> None:
        text = "---\r\nname: test\r\n---\n# Body\nContent\n"
        result = frontmatter.split_frontmatter(text)
        self.assertIsNotNone(result)
        self.assertEqual("name: test\r\n", result[0])
        self.assertEqual("# Body\nContent\n", result[1])

    def test_crlf_with_trailing_spaces_on_delimiter(self) -> None:
        text = "---  \r\nname: test\r\n---\t\r\nbody\r\n"
        result = frontmatter.split_frontmatter(text)
        self.assertIsNotNone(result)
        self.assertEqual("name: test\r\n", result[0])
        self.assertEqual("body\r\n", result[1])


if __name__ == "__main__":
    unittest.main()
