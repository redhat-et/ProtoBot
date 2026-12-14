# Drafting Table OpenCode fixture

The headless replay exercises the historical #77 baseline driver pinned to
OpenCode 1.18.30 until #77 re-runs it on v2. Run the deterministic headless
replay against the pinned binary:

```sh
PYTHONDONTWRITEBYTECODE=1 OPENCODE_BIN=/path/to/opencode-1.18.30/bin/opencode \
  python -m unittest discover -s tests/drafting-table -p 'test_*.py' -v
```

The driver builds the `ears-manager`, `source-control-manager`, and
`drafting-table-guard` binaries from the Go modules. Removal R1
([#406](https://github.com/redhat-et/ProtoBot/issues/406)) deleted the
`ears-manager` module, and removal R5
([#393](https://github.com/redhat-et/ProtoBot/issues/393)) deleted the
`source-control-manager` module, so the replay does not run until the
Drafting Table wiring is reworked and replacements are sourced
([#428](https://github.com/redhat-et/ProtoBot/issues/428)); re-enable the
replay with that change.

The driver provisions an isolated temporary Git project and uses a
loopback-only recorded model endpoint plus recording WMS and `gh` stubs. It
never edits the checkout or registered specification artifacts. The contract
fixture inputs, expected state, and deferred steps are in
`docs/architecture/fixtures/drafting-table-opencode-golden.jsonl`.

The actual `ears-manager artifact list` implementation is used by the guard
and verified directly; there is no CLI compatibility wrapper in this fixture.
The temporary `build` profile allows Bash so non-role redirection vectors reach
the guard. OpenCode 1.18.30 does not register a native `apply_patch` tool in the
resolved agent tool set. The fixture starts Drafting Table from a subdirectory,
then sends the documented `apply_patch` hook shape directly to the built guard
in both roles. It asserts root-relative `docs/vision.md` refusal and byte
preservation. A native OpenCode `apply_patch` invocation remains deferred; no
checked-out binding permission is changed.
