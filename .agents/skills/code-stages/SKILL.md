---
name: "code-stages"
description: >
  Documents the two-stage PR sequence for a new validator diagnostic
  code: a precursor Specification-class PR documenting the code in
  `Architecture.md` and `docs/architecture/ProtoBotV2.md`, then an
  Implementation-class PR adding the Go `Code*` constant under
  `validator/internal/`. Use when planning, triaging, or implementing
  an issue that adds a new validator diagnostic code, or when
  `scripts/check_validator_spec_parity.py` reports a code missing from
  `Architecture.md` alongside its split-gate guidance. Covers why the
  two PRs cannot be combined (the split gate rejects a diff mixing
  Specification-class and Implementation-class paths) and the
  commands that verify each stage.
---

# Validator diagnostic code: two-stage PR sequence

A new validator diagnostic (`Code*`) constant cannot land in the same
PR as its required documentation. Plan it as two PRs, in order.

## Why two PRs

`scripts/check_validator_spec_parity.py` (the `validator-spec-parity`
hook) requires every exported `Code*` constant under
`validator/internal/` to already be documented in
`validator/README.md`, `docs/architecture/ProtoBotV2.md`, and the
root `Architecture.md`. `Architecture.md` is a Specification-class
path; the validator Go packages are Implementation-class. The split
gate (`python3 scripts/lint.py --diff-profile [BASE]`,
[V2 path taxonomy, split gate, and check profiles](../../../AGENTS.md))
rejects any diff mixing those two classes, so the Go constant and the
`Architecture.md` entry it depends on cannot land together.

## The sequence

1. **Specification-class precursor PR.** Document the new diagnostic
   code in `Architecture.md` and `docs/architecture/ProtoBotV2.md`
   only — no `validator/` changes. `check_validator_spec_parity.py`
   only requires documentation for codes that already exist as Go
   constants, so this PR is unaffected by the hook. Land and merge it
   first.
2. **Implementation-class PR.** Add the Go constant, schema
   validation, reference checks, and tests under `validator/`, plus
   the `validator/README.md` diagnostic-code list entry.
   `check_validator_spec_parity.py` now passes because the precursor
   PR already documented the code.

[PR #1212](https://github.com/redhat-et/ProtoBot/pull/1212) is a
worked example of stage 1.

## Verifying each stage

- `python3 scripts/check_validator_spec_parity.py` — passes once every
  exported `Code*` constant is documented in all three locations.
- `python3 scripts/lint.py --diff-profile [BASE]` — exits non-zero
  (`Decision.Mixed`) if a diff still combines `Architecture.md` with
  `validator/` changes; split the diff across the two PRs above
  instead.
