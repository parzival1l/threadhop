# ThreadHop

ThreadHop is a read-only MCP server, written in Blood, that lets one coding agent find and read other agents' sessions (Claude Code, Codex, OpenCode, Antigravity), plus a desktop UI over the same index. `SPEC.md` is the contract; tick its Build Plan step when done. `README.md` is the user-facing page: keep its install snippets and tool example in step with `install.sh` and the server's real output. The original Python TUI lives on branch `v1-python`; nothing on `main` depends on it.

Layout: `src/` (server package `threadhop`; `src/ui` is the desktop UI package `threadhop.ui`), `tests/` (fixtures and `e2e.sh`), `bench/` (synthetic history, golden end-to-end test, benchmark), `install.sh`, `.github/workflows/ci.yml`.

- Toolchain: Blood 0.0.30 (`toolchain:` in `workspace.blood`, which holds the server package `.` and the desktop UI `src/ui`; keep `BLOOD_VERSION` in `.github/workflows/ci.yml` equal). Binary: `~/.blood/bin/blood` (add `~/.blood/bin` to `PATH`); it runs the pinned toolchain from `~/.blood/toolchains/`. On macOS arm64, 0.0.30 needs Apple Clang 17+ (Xcode 16.3+).
- The package tracks the latest Blood release. Upgrade: install with Blood's installer (`tools/install/install.sh --version X.Y.Z` in the Blood repo), then `BLOOD_TOOLCHAIN=X.Y.Z blood pkg update` and `BLOOD_TOOLCHAIN=X.Y.Z blood rewrite --to X.Y.Z` (preview, then `--apply`); `BLOOD_TOOLCHAIN=local` means the default toolchain, which may be the old one, then fix what `blood check`/`test`/`lint` report. `install.sh` reads the version from `workspace.blood`, so users get the new toolchain on their next install. CI's `blood-latest` job (non-blocking, daily) warns when a newer release breaks the package.
- Run every command from the repo root: tests read fixtures by relative path (`tests/fixtures/...`).
- `blood check` type-checks; `blood test` runs all tests (`-k NAME` to filter, `--show-output` for `dbg`); `blood lint` at the end.
- `blood pkg lock` after changing `deps`.
- Server binary: `blood build threadhop.server.main --release -o <out>`. End-to-end check: `tests/e2e.sh [<binary>]` (builds one when omitted; needs `jq`).
- New harness adapter: read the ADAPTER INTERFACE comment in `src/adapters/adapter.blood`, then add one arm in `read_source` and one in `discover` in `src/index.blood`.
- Tests use `std.r#test.TempDir` for every file they write. Never read or write real `~/.claude`, `~/.codex` or OpenCode data.

## Synthetic history (`bench/`)

- `python3 bench/gen_history.py --home /tmp/th-home --events N --golden` writes all four harnesses into a fake HOME; `python3 bench/check_gen.py --home /tmp/th-home --golden-ref bench/golden.json` validates it.
- Golden end-to-end test: `python3 bench/golden_e2e.py [--bin target/threadhop]` generates a small golden HOME, runs the server against it (HOME, XDG_CACHE_HOME and XDG_DATA_HOME in a temp dir) and asserts every fact in `bench/golden.json` through MCP `tools/call`. It builds `target/threadhop` (release) when missing; rebuild after changing `src/`. Exits 1 on any failed fact.
- End-to-end tests assert against `bench/golden.json` (fixed IDs, terms and positions; independent of `--seed`/`--events`). If you change golden content, regenerate it with the default `--end` and commit it.
- When an adapter's reading of a format differs from `check_gen.py`'s reference reader, fix whichever one disagrees with the format research, and keep the two in step.
- Benchmark: `python3 bench/run_bench.py --synthetic 300000` (or `--home DIR`); it uses `target/threadhop` and a temp cache dir. See `bench/README.md`.

## Desktop UI (`src/ui`, package `threadhop.ui`)

- Its own workspace member so the server binary links no GPU, window or font libraries. Read-only like the server: it writes only the cache, taking `writer.lock` for one refresh at a time.
- Modeled on the v1 Python Textual TUI (branch `v1-python`) as a native app: session list + transcript pane (conversation blocks, tool runs boxed, toggleable turn navigator column), search and `?` help as modals, contextual footer. `model.blood` is the pure view model (`State`, `update`'s `Req` queue); `store.blood` runs the requests with the `threadhop.index` / `threadhop.tools.find` helpers (no SQL of its own); `app.blood` draws; `commands.blood` is the key registry the footer and help overlay read (add a key there and bind it in `bind_keys`); `theme.blood` holds the OpenCode dark/light palette; `main.blood` runs the `ui.app.Runner` loop and reads the macOS title-bar insets (`chrome_top`/`chrome_left`) so the top bar clears the traffic lights. Tests: `model_tests` (view model, registry, layout helpers), `store_tests` (fixtures), `app_tests` (keys and clicks through headless `ui.FakeShell`).
- Keys use pkg/ui's `cmd` modifier (Command on macOS, Ctrl elsewhere): Cmd+F search, Cmd+C copy address, Cmd+Q quit (the native app menu's Quit arrives as `on_quit`). pkg/ui builds the menu bar itself (App/Edit/View/Window) and names it from the bundle's `CFBundleDisplayName`.
- Build: `blood build threadhop.ui.main --release -o target/threadhop-ui`. Linux needs clang 19+, a Vulkan driver, wgpu-native v29 in `/usr/local/{include/webgpu,lib}` and the Wayland, XCB, xkbcommon, FreeType, HarfBuzz and Fontconfig dev packages (see Blood's `pkg/ui/README.md`); macOS needs Xcode Command Line Tools 16.3+ and builds natively only.
- Screenshots without a display (Linux, offscreen wgpu; lavapipe works): `HOME=/tmp/th-home target/threadhop-ui [ADDRESS] [--search Q] [--keys] [--light] [--no-outline] [--size 1280x800] --headless-render out.png --frames 6`.
- macOS app bundle: on a Mac, `src/ui/macos/make_app.sh` builds the release binary and writes `target/ThreadHop.app` (Info.plist with `CFBundleName`/`CFBundleDisplayName` ThreadHop and `NSHighResolutionCapable`, ad-hoc signed; `--icon PNG`, `--sign ID`, `-o DIR`, `--bin PATH`). Keep it POSIX sh.

## Installer (`install.sh`)

- POSIX sh, run as `curl -fsSL .../install.sh | sh`; check it with `shellcheck -s sh install.sh`. It never edits client configs; it prints the snippets.
- Test it against a local checkout without touching your HOME: `env -i HOME=$(mktemp -d) PATH=/usr/bin:/bin THREADHOP_REPO=file://$PWD THREADHOP_REF=<branch> sh install.sh` (commit first: it fetches the ref), then pipe a JSON-RPC `initialize` and `tools/list` into `$HOME/.local/bin/threadhop-mcp`.
