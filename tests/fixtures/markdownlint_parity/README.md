# markdownlint Parity Fixtures

This directory holds the shared fixture corpus for the behavioral parity
test between the offline Python Markdown checks and markdownlint-cli2.
The checks emulate markdownlint rules in the offline gate. This corpus
proves they agree on edge cases.

Tracked files:

- `md013.md`, `md018.md`, `md029.md`, and `md049.md` hold the edge cases for
  `MD013/line-length`, `MD018/no-missing-space-atx`, `MD029/ol-prefix`, and
  `MD049/emphasis-style`. Each construct sits in its own group with a short
  `<!-- case: name -->` comment. Lines over 80 columns and lines that
  trip a rule are intentional.
- `md013.json`, `md018.json`, `md029.json`, and `md049.json` record the line
  numbers that markdownlint-cli2 v0.24.2 flags (the version frozen in
  `.github/pre-commit-ci.yaml`).
- This README explains the corpus.

## How the parity test works

`scripts/test_markdown_gate_parity.py` compares its three sources:

1. The Python checker (`scripts/check_markdown_line_length.py`,
   `scripts/check_markdown_atx_headings.py`,
   `scripts/check_markdown_emphasis_style.py`, or
   `scripts/check_markdown_ol_prefix.py`) applied to the fixture.
2. The recorded line numbers in the JSON file.
3. A live markdownlint-cli2 run with `.github/markdownlint-cli2.yaml`,
   when the binary is available.

The Python checkers and the recordings must always agree. When
markdownlint-cli2 is available, all three must agree. `--record`
regenerates the JSON recordings from a live run. A parity defect is a
bug in a checker, not a reason to record a mismatch.

The fixture files are excluded from the repository's Markdown hooks
(`.pre-commit-config.yaml`, `.github/pre-commit-ci.yaml`) because they
are intentionally non-compliant. Wider rule coverage (for example
MD041) is noise here; the test compares only the rules in `_CASES`.
Do not add the fixture directory to the `ignores` in
`.github/markdownlint-cli2.yaml`; markdownlint-cli2 applies `ignores`
even to explicit file arguments, which would void the parity oracle.

## Not covered (known differences)

Shapes where the Python checkers and markdownlint deliberately differ
are excluded from this corpus. The checker docstrings document them:

- `strict: true` line length handling.
- Multi-line link reference definitions (the Python check validates a
  definition only on one line).
- Lazy continuation inside container blocks, for example a list, a
  blank line, and a 4-space indented line (micromark does not treat it
  as an indented code block).
- ATX headings with seven or more `#` characters.
- Leading-space ATX heading lines (three spaces, then a hash).
  markdownlint's MD018 anchors at column 0; the Python check allows
  up to three leading spaces.
- Lines that end with a `#` run (`#123 #`). markdownlint exempts them.
- Changing ordered-list marker delimiters (`.` vs `)`) between items at
  the same indentation (MD029 treats both delimiters as feeding a shared
  numbering sequence).
- Indented (four-or-more-space) code blocks (MD029 treats their content
  through generic indentation rules rather than recognizing them as code
  blocks).
- Blockquote interior continuation lines using `>` prefixes (MD029
  models the blockquote marker closing a shallower list, but does not
  track nested blockquote containers).
- Tab characters in leading indentation (MD029 counts literal space
  characters only).
- Markdownlint inline configuration directives (`<!-- markdownlint-disable ... -->`,
  `<!-- markdownlint-disable-next-line ... -->`) are not honored by MD029
  (only MD013 implements directive masking).

Frontmatter is covered because both sides skip it. HTML and math blocks
are covered because neither side masks them.

## Adding a fixture

Add the construct to the fixture file, then run
`python3 scripts/test_markdown_gate_parity.py --record` to regenerate the
JSON recordings, and confirm the test passes. Keep the fixture lines
ordered by construct group so the file reads well. Do not trailing-pad
lines; hygiene hooks would rewrite them.
