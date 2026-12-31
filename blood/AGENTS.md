# ThreadHop in Blood

Blood package for the read-only session-search MCP server. `SPEC.md` is the contract; tick its Build Plan step when done.

- Toolchain: Blood 0.0.28 (`toolchain:` in `package.blood`). Binary: `~/.blood/bin/blood` (add `~/.blood/bin` to `PATH`).
- Run every command from `blood/`: tests read fixtures by relative path (`tests/fixtures/...`).
- `blood check` type-checks; `blood test` runs all tests (`-k NAME` to filter, `--show-output` for `dbg`); `blood lint` at the end.
- `blood pkg lock` after changing `deps`.
- `blood build <namespace.main> -o <out>` once a `main` exists (step 2 adds the server entry).
- New harness adapter: read the ADAPTER INTERFACE comment in `src/adapters/adapter.blood`, then add one arm in `read_source` and one in `discover` in `src/index.blood`.
- Tests use `std.r#test.TempDir` for every file they write. Never read or write real `~/.claude`, `~/.codex` or OpenCode data.
