# ThreadHop repository guidance

The repository is transitioning from Python to TypeScript incrementally.

- Use `AGENTS.md` for repository and directory-level agent instructions
  everywhere in this repository. Do not create `CLAUDE.md` instruction files.
- `legacy/` contains the runnable Python application, its tests, plugin, and
  historical design/release documents. Read `legacy/AGENTS.md` for that code;
  its paths are relative to `legacy/` unless stated otherwise.
- The active TypeScript path is the history index, daemon, and MCP server
  described below. File-based `peek` remains as the first lesson.
- `docs/research/` collects evidence. It does not mandate a shared model.
- One root TypeScript ESM package is configured with strict typechecking,
  Vitest, and stable Effect 3 (including Effect Schema). `src/` holds source and
  `tests/` holds TypeScript tests. Use `npm ci` and `npm run check`.
- The first helper is `src/session-label.ts`. Avoid speculative packages and frameworks.
- `src/conversation.ts` defines the initial text-facing session/message/turn
  schemas for peek. Do not treat
  these small values as a lossless schema for every provider's data.
- `src/turns.ts` selects and renders existing turns without filesystem access.
- `src/claude-transcript.ts` parses main-agent Claude JSONL into turns and
  diagnostics, with an Effect wrapper for read-only file access.
- `src/cli.ts` runs the history commands (`sessions`, `search`, `read`, …),
  `daemon`, `mcp`, and file-based `peek <path> --last 1`. `npm run build` emits `src/` to ignored `dist/`; subprocess tests
  rebuild the CLI before running. Keep the root Python launcher unchanged.
- Keep the existing Python app usable while developing its successor. Root
  launch/install and marketplace discovery paths are compatibility surfaces.
- CI and publishing are disabled; workflows are parked in `.github/workflows-disabled/`. Do not re-enable them without an explicit request. Python tests live in `legacy/tests/`.
- Do not alter real transcript files or the user's application database in
  tests. Use small sanitized fixtures and temporary paths.
- Preserve the user's agreed scope: turns counted from human prompt through
  last assistant response. Pi was added to the source scope with the history
  MCP server; Cursor and T3 Code are not implemented yet.
- History architecture: `src/sources/` has one read-only adapter per agent,
  each producing `NormalizedSession` values (`src/history/model.ts`).
  `src/index/` stores them in SQLite with FTS5 (`history.db` under
  `THREADHOP_HOME`, default `~/.config/threadhop`, separate from the legacy
  `sessions.db`). `src/api/contract.ts` is the single contract: Effect
  schemas per operation, from which MCP tool schemas and the OpenAPI document
  are generated. `src/api/service.ts` implements each operation once.
  `src/daemon.ts` serves it on 127.0.0.1 with a bearer token in
  `daemon.json`; the CLI, `src/mcp.ts`, and any UI are thin clients through
  `src/client.ts`. Keep enum-like SQL columns built from the model's constants.
- No LLM calls anywhere in the history path. Reads return exactly the
  exchanges requested, without trimming or summaries; lists are paged.
