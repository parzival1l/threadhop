# Synthetic history and benchmarks

`gen_history.py` writes realistic Claude Code, Codex, OpenCode and Antigravity history into a fake HOME, in each harness's real on-disk shape. `check_gen.py` reads it back and validates it. Both are stdlib-only Python 3 and do not depend on the Blood code.

## Generate

```bash
python3 blood/bench/gen_history.py --home /tmp/th-home --events 300000 --golden
python3 blood/bench/check_gen.py --home /tmp/th-home --golden-ref blood/bench/golden.json
```

- `--events N`: main-agent events (prompt, thinking, reply, tool_call, tool_result), split evenly across `--harness` (default `claude,codex,opencode,antigravity`). Decoys (subagents, sidechains, injected context, backups, `transcript.jsonl`, chunks) are written on top.
- `--seed S` (default 1) makes the output byte-identical between runs. `--end ISO` (default `2026-12-31T00:00:00Z`) is the newest timestamp; history spans the 90 days before it.
- 300,000 events take about 16 s and write about 300 MB of sources plus about 130 MB of decoys.
- `<home>/manifest.json` holds the per-harness counts that `check_gen.py` compares against.
- The generator replaces only the harness directories it writes inside `--home`, and it refuses your real home directory.

Layout written: `~/.claude/projects/<slug>/<uuid>.jsonl` (with `subagents/` and `agent-*.jsonl` decoys), `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`, `~/.local/share/opencode/opencode.db` (WAL, with the newest sessions in uncheckpointed frames), and `~/.gemini/antigravity{,-cli,-backup}/` (brain transcripts, chunks, `conversation_summaries.db`, annotations, artifacts). The formats follow the format research and the Claude fixtures.

## Golden facts

`--golden` adds two fixed sessions per harness and writes `<home>/golden.json`. The content, IDs and positions do not depend on `--seed` or `--events`, so `blood/bench/golden.json` (generated with the default `--end`) is the committed reference that end-to-end tests assert against. Golden sessions count toward `--events`.

| Key | Meaning |
| --- | --- |
| `sessions[]` | `harness`, `id`, `cwd`, `title`, `started_at`, and per turn the expected event kinds in order |
| `terms[]` | A rare term occurring in exactly one main-agent event: `harness`, `session`, `turn`, `event`, `kind`. There is one per kind per harness |
| `shared_terms[]` | A term with exactly one hit in each harness |
| `edited_paths[]` | `path` (filter with the `match` substring) named by exactly `k` tool calls, listed in `calls` |
| `fail_then_pass[]` | The same `command` fails (`is_error` true) and then passes in one turn; `error_signal` says how each harness encodes the failure |
| `absent_terms[]` | Terms written only into content ThreadHop must skip (`where` names it); `find` must return nothing |

Turn and event numbers follow SPEC addresses: e1 is the prompt, and each assistant step contributes thinking, reply, tool_call and tool_result in that order.

## Benchmark (stub)

`run_bench.py` starts the server binary (`blood/target/threadhop`, or `--bin` / `THREADHOP_BIN`), drives it over MCP stdio, and times `find` and `outline` against the SPEC targets. It is a stub until the server lands (SPEC step 2). Its TODO list covers the build path, the cold-index timing and the freshness check. Synthetic run:

```bash
python3 blood/bench/run_bench.py --synthetic 300000
```

On your Mac, against real history (read-only; the server writes only its own cache):

```bash
python3 blood/bench/run_bench.py --home ~
```
