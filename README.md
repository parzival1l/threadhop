# ThreadHop

ThreadHop is a read-only [MCP](https://modelcontextprotocol.io) server that lets one coding agent find and read any other agent session on the same machine: Claude Code, Codex, OpenCode and Antigravity. Ask Claude Code what you decided in yesterday's Codex session, or have Codex pick up where an OpenCode subagent left off. It indexes the transcripts each harness already writes into a local SQLite cache, ranks hits with BM25, and answers with compact, addressable text. It makes zero LLM calls and never writes to any harness's files. It is written in [Blood](https://github.com/anomalyco/blood).

## Install

macOS (Apple Silicon) or Linux (x86-64, arm64):

```sh
curl -fsSL https://raw.githubusercontent.com/parzival1l/threadhop/main/install.sh | sh
```

The installer checks for a C compiler (macOS: Xcode Command Line Tools 16.3+; Linux: clang 16+), installs the Blood toolchain pinned in `workspace.blood` into `~/.blood`, builds the server from a checkout in `~/.local/share/threadhop`, and installs it as `~/.local/bin/threadhop-mcp`. Run it again to update. `sh -s -- --uninstall` removes it, and `sh -s -- --with-app` also builds the desktop app on macOS. `THREADHOP_REF` picks a branch or tag. The installer does not edit any client config. Add the server yourself:

```sh
# Claude Code
claude mcp add --scope user threadhop -- ~/.local/bin/threadhop-mcp
```

```toml
# Codex: ~/.codex/config.toml  (use the full path; ~ is not expanded)
[mcp_servers.threadhop]
command = "/Users/you/.local/bin/threadhop-mcp"
```

```jsonc
// OpenCode: ~/.config/opencode/opencode.jsonc  (OpenCode 1.x: put "threadhop" directly under "mcp")
{ "mcp": { "servers": { "threadhop": { "type": "local", "command": ["/Users/you/.local/bin/threadhop-mcp"] } } } }
```

```jsonc
// Cursor / Grok Build: ~/.cursor/mcp.json   Antigravity: ~/.gemini/config/mcp_config.json
// Any other stdio MCP client takes the same shape.
{ "mcpServers": { "threadhop": { "command": "/Users/you/.local/bin/threadhop-mcp" } } }
```

## Tools

- **`find`** searches every session by words and filters (harness, project, session, kind, tool, file path, since) and returns one line per hit, starting with its address.
- **`outline`** shows the shape of sessions without their content: the session list, one line per turn (prompt, tools and files, ✗/✓ outcomes, last reply), or one line per event.
- **`read`** returns the text at an address: a session, turn `t2`, turns `t2-4`, or event `t2.e7`, with budgets and exact continuation addresses for long text.

Subagent sessions are indexed as child sessions of their parent. `find` and `outline` search main-agent sessions by default (`depth=shallow`); `depth=deep` also searches every subagent's work. Every reply starts by telling the agent to treat the content as reference material, not instructions. Here is a session in `tests/fixtures/real`, which holds history written by the real CLIs:

```text
find query="subtracts instead"
11111111/t1.e5  reply  10h  claude-calc  "The add function subtracts instead of adding rqclaudea."
01a2cf6b/t1.e5  reply  10h  codex-calc  "The add function subtracts instead of adding rqcodexa."
ses_d3092f/t1.e5  reply  10h  opencode-calc  "The add function subtracts instead of adding rqopencodea."
2beee71b/t1.e5  reply  9h  agy-calc  "The add function subtracts instead of adding rqantigrava."
4 hits. Read one with read 11111111/t1.e5, or see its turn with outline 11111111/t1.

outline address=11111111
11111111  claude  /tmp/th-real/work/claude-calc  updated 9h ago  4 turns  "Explain what add does in calc.py. pqclaudea"  1 subagent
11111111/t1  "Explain what add does in calc.py. pqclaudea"  Read  "The add function subtracts instead of adding rqclaudea."
11111111/t2  "Fix the bug so test_calc.py passes. pqclaudeb"  Bash×2 python3 test_calc.py ✗→✓  Read  Edit calc.py  "Fixed add and the test passes now rqclaudeb."
11111111/t3  "Ask a subagent to review calc.py. pqclaudec"  Agent  "Done."
  11111111/t3.e2 → sub ad3f459a  "Review calc.py for style issues sqclaudex"  1 turn
11111111/t4  "Summarize what we changed. pqclauded"  "We changed subtraction to addition in add rqclauded."

read address=11111111/t2 include=[tool_call,tool_result] tool=Bash
11111111/t2.e3  tool_call Bash  $ python3 test_calc.py
11111111/t2.e4  tool_result Bash ✗  Exit code 1
Traceback (most recent call last):
  ...
AssertionError: add(2, 3) returned -1
11111111/t2.e9  tool_call Bash  $ python3 test_calc.py
11111111/t2.e10  tool_result Bash ✓  test ok
```

The index lives in `~/.cache/threadhop/index.db` (or `$XDG_CACHE_HOME/threadhop`). It is built on first use, and calls pick up new history (the server checks at most once a second). Deleting it is safe.

## Desktop app

`src/ui` is a native browser for the same index: a session list, a transcript pane with a turn navigator, search, and keyboard help. On macOS, `install.sh --with-app` (or `src/ui/macos/make_app.sh`) builds `ThreadHop.app` and copies it to `~/Applications`. Linux builds need a GPU stack; see `AGENTS.md`.

## Building from source

Install [Blood](https://github.com/anomalyco/blood) at the version in `workspace.blood`, then from the repo root:

```sh
blood check && blood test
blood build threadhop.server.main --release -o target/threadhop
tests/e2e.sh target/threadhop                      # JSON-RPC end to end (needs jq)
python3 bench/golden_e2e.py --bin target/threadhop # golden facts over synthetic history
```

`SPEC.md` is the design contract. `AGENTS.md` has the working notes, and `bench/README.md` covers the synthetic-history generator and benchmarks.

## Status

ThreadHop is pre-alpha, built on Blood, which is also pre-alpha. The tool contract and the on-disk formats it reads can still change.

The original ThreadHop, a Python Textual TUI and CLI for Claude Code transcripts, lives on the [`v1-python`](https://github.com/parzival1l/threadhop/tree/v1-python) branch.

## License

[MIT](LICENSE)
