# Synthetic history and benchmarks

`gen_history.py` writes realistic Claude Code, Codex, OpenCode and Antigravity history into a fake HOME, in each harness's real on-disk shape. `check_gen.py` reads it back and validates it. Both are stdlib-only Python 3 and do not depend on the Blood code.

## Generate

```bash
python3 blood/bench/gen_history.py --home /tmp/th-home --events 300000 --golden
python3 blood/bench/check_gen.py --home /tmp/th-home --golden-ref blood/bench/golden.json
```

- `--events N`: main-agent events (prompt, thinking, reply, tool_call, tool_result), split evenly across `--harness` (default `claude,codex,opencode,antigravity`). Subagent sessions and decoys (sidechains, injected context, backups, `transcript.jsonl`, chunks) are written on top.
- `--seed S` (default 1) makes the output byte-identical between runs. `--end ISO` (default `2026-12-31T00:00:00Z`) is the newest timestamp; history spans the 90 days before it.
- 300,000 events take about 16 s and write about 300 MB of sources plus about 130 MB of decoys.
- `<home>/manifest.json` holds the per-harness counts that `check_gen.py` compares against.
- The generator replaces only the harness directories it writes inside `--home`, and it refuses your real home directory.

Layout written: `~/.claude/projects/<slug>/<uuid>.jsonl` (with `subagents/` and `agent-*.jsonl` child sessions), `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`, `~/.local/share/opencode/opencode.db` (the release layout: v1 `session`/`message`/`part` tables) and `opencode-next.db` (the v2 pre-release layout, about a fifth of the sessions), both WAL with the newest sessions in uncheckpointed frames, and `~/.gemini/antigravity{,-cli,-backup}/` (brain transcripts, chunks, `conversation_summaries.db`, annotations, artifacts). The formats follow the format research and the history real CLIs wrote (`tests/fixtures/real/`).

## Golden facts

`--golden` adds two fixed sessions per harness and writes `<home>/golden.json`. The content, IDs and positions do not depend on `--seed` or `--events`, so `blood/bench/golden.json` (generated with the default `--end`) is the committed reference that end-to-end tests assert against. Golden sessions count toward `--events`.

| Key | Meaning |
| --- | --- |
| `sessions[]` | `harness`, `id`, `cwd`, `title`, `started_at`, and per turn the expected event kinds in order |
| `terms[]` | A rare term occurring in exactly one main-agent event: `harness`, `session`, `turn`, `event`, `kind`. There is one per kind per harness |
| `shared_terms[]` | A term with exactly one hit in each harness |
| `edited_paths[]` | `path` (filter with the `match` substring) named by exactly `k` tool calls, listed in `calls` |
| `fail_then_pass[]` | The same `command` fails (`is_error` true) and then passes in one turn; `error_signal` says how each harness encodes the failure |
| `absent_terms[]` | Terms written only into content ThreadHop must skip (`where` names it); `find` must return nothing, also with `include_subagents=true` |
| `child_sessions[]` | Subagent sessions: `harness`, `id`, `parent`, `parent_turn` (the turn whose tool call spawned it), `where`, and per turn the expected event kinds |
| `subagent_terms[]` | A term only in a child session's event (`session`, `turn`, `event`, `kind`): hidden from `find` by default, found with `include_subagents=true` |

Turn and event numbers follow SPEC addresses: e1 is the prompt, and each assistant step contributes thinking, reply, tool_call and tool_result in that order.

## Golden end-to-end test

```bash
cd blood && python3 bench/golden_e2e.py        # builds target/threadhop (release) when missing
```

Generates a small golden HOME (2,000 events by default, `--events N` for more) and checks every fact above through MCP `tools/call` against the server binary, with HOME, XDG_CACHE_HOME and XDG_DATA_HOME inside a temp dir: each term at its exact address and kind, shared terms once per harness, edited paths through `find path=… tool=<edit tool>` and in the outline, fail-then-pass through `read … tool=<shell tool>` and `✗→✓` in the outline, absent terms with no hits, subagent terms only with `include_subagents`, each child session's parent link in `outline`, tool-result terms only with `kind=[tool_result]`, and each golden session's harness, cwd, turn count and per-turn event kinds. It also checks that the generated `golden.json` still equals the committed one. Exits 1 on any failed fact.

## Benchmark

`run_bench.py` starts the server binary (`blood/target/threadhop`, or `--bin` / `THREADHOP_BIN`) over MCP stdio and measures what SPEC's performance targets name:

| Row | How |
| --- | --- |
| full index build | The first tool call, which ingests every source into an empty cache; MB/s of source bytes (JSONL files plus OpenCode's DB and WAL) |
| find, one rare term | p50/p95 over 50 terms that occur in 1–3 events, drawn from the index's FTS5 vocabulary |
| find, three common terms | p50/p95 over 50 queries of three words from the 60 most frequent terms |
| outline / read | p50/p95 of the session list, one session, one turn, a turn read and an event read |
| freshness, no changes | The same call after the server's 1 s throttle has passed (so it stats every source) minus the call right after it |

The OK/MISS column compares the p50 with the target; p95 is in the notes. Every call also includes MCP stdio round-trips, as a client sees them. The script exits 1 when a row misses.

### On your Mac, against real history

```bash
curl -fsSL https://blood-lang.org/install.sh | sh     # Blood fetches the pinned 0.0.30 on first build
export PATH="$HOME/.blood/bin:$PATH"
cd blood && blood build threadhop.server.main --release -o target/threadhop && cd ..
python3 blood/bench/run_bench.py --home ~
```

On Apple Silicon, Blood 0.0.30 needs Apple Clang 17 or newer (Xcode 16.3+ or its Command Line Tools; check with `clang --version`), or upstream Clang 18+ via `BLOOD_CC`. To install the pinned version explicitly instead of the latest, pass `sh -s -- --version 0.0.30`.

Your history is only read. The server builds its index in a fresh temporary cache dir (it is the only thing written, and it is deleted afterwards; `--keep` keeps it, `--cache DIR` uses an empty dir of your choice), so a real `~/.cache/threadhop` is never touched. The script itself only reads that cache, to count sources and sample search terms. A session that is being written during the run can add work to the freshness row.

### Synthetic

```bash
python3 blood/bench/run_bench.py --synthetic 300000      # generate into a temp HOME, benchmark, delete both
python3 blood/bench/run_bench.py --home /tmp/th-home     # a HOME already written by gen_history.py
```

With a HOME other than your own, the server also gets `XDG_DATA_HOME=<home>/.local/share`, so OpenCode is read from inside it.
