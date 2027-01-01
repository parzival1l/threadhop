#!/usr/bin/env python3
"""Synthetic coding-agent history for ThreadHop benchmarks and end-to-end tests.

Writes realistic history in the real on-disk shapes of Claude Code, Codex CLI,
OpenCode (SQLite: release v1 tables, plus a v2 pre-release DB) and Antigravity into a fake
HOME. Stdlib only.

    python3 blood/bench/gen_history.py --home /tmp/th-home --events 300000 [--seed 1]
        [--harness claude,codex,opencode,antigravity] [--golden] [--end 2026-12-31T00:00:00Z]

Every harness writer renders the same harness-neutral model:

    session -> turns -> steps; a turn is a prompt plus steps;
    a step is [thinking] [reply] [tool call [tool result]]

so the event numbering ThreadHop is meant to produce is known for every session:
e1 is the prompt, then for each step its thinking, reply, tool_call and tool_result,
in that order. `--events N` counts these events (prompt, thinking, reply, tool_call,
tool_result) over main-agent sessions only. Subagent sessions come on top: ThreadHop indexes
them as child sessions, searched only at depth=deep (the default, shallow, covers main-agent sessions). Decoys
(sidechain copies, injected context, backups) come on top too and must never be indexed.

Outputs besides the history:
  <home>/manifest.json   parameters and per-harness counts (sessions, turns, events by kind)
  <home>/golden.json     with --golden: known facts for exact end-to-end assertions
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import random
import shutil
import sqlite3
import sys
import time
import uuid

HARNESSES = ("claude", "codex", "opencode", "antigravity")
KINDS = ("prompt", "thinking", "reply", "tool_call", "tool_result")
DEFAULT_END = "2026-12-31T00:00:00Z"
SPAN_DAYS = 90
USER_HOME = "/Users/dev"  # paths inside transcripts look like a Mac user's

DUMPS = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode


def jl(obj) -> str:
    return DUMPS(obj) + "\n"


# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------

def parse_iso(s: str) -> int:
    d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if d.tzinfo is None:
        d = d.replace(tzinfo=dt.timezone.utc)
    return int(d.timestamp() * 1000)


def iso_ms(ms: int) -> str:
    d = dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc)
    return d.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms % 1000:03d}Z"


def iso_s(ms: int) -> str:
    return dt.datetime.fromtimestamp(ms // 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sqlite_time(ms: int) -> str:
    d = dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc)
    return d.strftime("%Y-%m-%d %H:%M:%S.") + f"{(ms % 1000) * 1000:06d}+00:00"


def set_mtime(path: str, ms: int) -> None:
    os.utime(path, (ms / 1000, ms / 1000))


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

COMMON = """the to and a of is it in that for this we be on not with as are if so but can
should now then when it's from at by or have will just also one more only need what there
which before after because still into first same both each make sure check run test fix
change add file function call value return error case line code type update instead path
way other back keep look see work issue problem since without again where then here all
some any still already probably actually maybe looks like seems right wrong new old next
last part rest whole empty missing extra current previous because once twice every""".split()

TECH = """config cache index query token session cursor buffer parser schema migration
handler request response client server router middleware payload offset range batch stream
chunk worker queue retry timeout callback promise async await thread lock mutex channel
socket header encoder decoder serializer validator fixture mock stub assertion benchmark
profile latency throughput memory allocation pointer slice vector iterator closure trait
interface struct enum module package import export dependency build compile lint format
commit branch merge rebase diff patch hook plugin adapter event state reducer component
props render effect context provider store selector action dispatch column table row
transaction rollback constraint foreign primary key unique null default nullable integer
string boolean array object map set tuple generic lifetime borrow mutable reference ownership
panic unwrap result option future executor runtime scheduler deadline cancel signal
environment variable secret credential permission scope tenant user account auth login
logout refresh expiry jwt oauth cookie csrf cors endpoint route controller service
repository entity model view template layout style theme widget modal dialog toast
pagination filter sort search rank score weight snippet highlight tokenizer stemmer
ngram analyzer segment shard replica leader follower heartbeat lease snapshot wal journal
checkpoint compaction vacuum pragma sqlite postgres redis kafka grpc protobuf json yaml
toml csv parquet arrow dataframe tensor gradient epoch metric loss accuracy dataset split
prompt completion embedding vector cosine latency p99 regression flaky deterministic seed
fixture snapshot golden coverage mutation property fuzz harness ci pipeline workflow
docker container image volume ingress cluster node pod deployment rollout canary""".split()

DOMAINS = {
    "threadhop": ("py", "threadhop_core", "transcript session bookmark indexer message turn outline ticket summary copier".split()),
    "payments-api": ("go", "internal", "invoice ledger charge refund webhook customer payout currency settlement dispute".split()),
    "web-dashboard": ("ts", "src", "chart widget filter panel layout theme sidebar tooltip legend timeline".split()),
    "ingest-pipeline": ("py", "ingest", "record batch shard parquet partition watermark sink source checkpoint backfill".split()),
    "blood-compiler": ("rs", "src", "lexer parser token span diagnostic borrow typeck lowering codegen resolver".split()),
    "mobile-app": ("ts", "src", "screen navigation auth profile notification onboarding avatar feed settings deeplink".split()),
    "infra-tools": ("go", "cmd", "cluster node deploy secret ingress rollout manifest helm terraform drift".split()),
    "search-service": ("rs", "src", "posting segment shard scorer analyzer merger docvalues skiplist collector highlighter".split()),
    "docs-site": ("ts", "src", "page markdown sidebar slug frontmatter navbar search redirect sitemap changelog".split()),
    "ml-eval": ("py", "evals", "dataset metric rubric grader sampler judge leaderboard calibration prompt checkpoint".split()),
}

VERBS = """parse load fetch build render resolve validate normalize compute merge split flush
open close read write encode decode serialize apply handle dispatch register emit collect
filter sort rank index scan refresh retry schedule cancel spawn drain reset init create
update delete find lookup insert upsert attach detach compact rebuild migrate""".split()

ADJ = "byte raw last next pending active stale cached default max min total partial full local remote".split()


def zipf_cum(n: int, s: float = 1.07) -> list:
    acc, out = 0.0, []
    for r in range(1, n + 1):
        acc += 1.0 / (r ** s)
        out.append(acc)
    return out


def camel(parts):
    return parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:])


def pascal(parts):
    return "".join(p[:1].upper() + p[1:] for p in parts)


class Project:
    """One code base: language, paths, identifiers and commands."""

    def __init__(self, name: str, rng: random.Random):
        lang, pkg, nouns = DOMAINS[name]
        self.name, self.lang, self.pkg, self.nouns = name, lang, pkg, nouns
        self.cwd = f"{USER_HOME}/code/{name}"
        self.branch = rng.choice(["main", "main", "main", f"fix/{nouns[0]}-{rng.choice(VERBS)}", f"feat/{nouns[1]}"])
        ids = set()
        while len(ids) < 300:
            v, n, a = rng.choice(VERBS), rng.choice(nouns), rng.choice(ADJ + nouns)
            shape = rng.random()
            parts = [v, a, n] if rng.random() < 0.4 else [v, n]
            if lang in ("py", "rs"):
                ids.add("_".join(parts) if shape < 0.8 else pascal([a, n]))
            elif lang == "go":
                ids.add(pascal(parts) if shape < 0.5 else camel(parts))
            else:
                ids.add(camel(parts) if shape < 0.75 else pascal([a, n]))
        self.idents = sorted(ids)
        rng.shuffle(self.idents)
        self.ident_cw = zipf_cum(len(self.idents), 1.0)
        self.types = [pascal([n]) for n in nouns] + [pascal([n, "Error"]) for n in nouns[:4]]
        self.files, self.tests = [], []
        for n in nouns:
            if lang == "py":
                self.files.append(f"{pkg}/{n}.py")
                self.tests.append(f"tests/test_{n}.py")
            elif lang == "ts":
                sub = rng.choice(["components", "lib", "hooks", "api", "store"])
                fn = camel([n]) if sub != "components" else pascal([n])
                ext = "tsx" if sub == "components" else "ts"
                self.files.append(f"src/{sub}/{fn}.{ext}")
                self.tests.append(f"src/{sub}/{fn}.test.{ext}")
            elif lang == "rs":
                self.files.append(f"src/{n}.rs")
                self.tests.append(f"tests/{n}_test.rs")
            else:
                self.files.append(f"{pkg}/{n}/{n}.go")
                self.tests.append(f"{pkg}/{n}/{n}_test.go")
        self.files += {"py": ["pyproject.toml", "README.md"], "ts": ["package.json", "tsconfig.json"],
                       "rs": ["Cargo.toml", "src/lib.rs"], "go": ["go.mod", "Makefile"]}[lang]
        self.file_cw = zipf_cum(len(self.files), 0.9)

    def ident(self, rng):
        return rng.choices(self.idents, cum_weights=self.ident_cw)[0]

    def file(self, rng, absolute=True):
        f = rng.choices(self.files, cum_weights=self.file_cw)[0]
        return f"{self.cwd}/{f}" if absolute else f

    def test_file(self, rng):
        return rng.choice(self.tests)

    def test_cmd(self, rng, target=None):
        t = target or self.test_file(rng)
        return {
            "py": [f"uv run pytest {t} -q", "uv run pytest -q", f"uv run pytest {t} -x -k {rng.choice(self.nouns)}"],
            "ts": [f"pnpm vitest run {t}", "pnpm test", f"pnpm vitest run {t} -t {rng.choice(self.nouns)}"],
            "rs": [f"cargo test --test {t.split('/')[-1][:-3]}", "cargo test", f"cargo test {rng.choice(self.nouns)}"],
            "go": [f"go test ./{t.rsplit('/', 1)[0]}/", "go test ./...", f"go test ./{t.rsplit('/', 1)[0]}/ -run Test{pascal([rng.choice(self.nouns)])}"],
        }[self.lang][rng.randrange(3)]

    def check_cmd(self, rng):
        return rng.choice({
            "py": ["ruff check .", f"uv run mypy {self.pkg}", "ruff format --check ."],
            "ts": ["pnpm tsc --noEmit", "pnpm lint", "pnpm build"],
            "rs": ["cargo clippy --all-targets -- -D warnings", "cargo build", "cargo fmt --check"],
            "go": ["go vet ./...", "golangci-lint run", "go build ./..."],
        }[self.lang])


SYLLABLES = ("ba be bi bo bu ca ce co cu da de di do fa fe fi fo ga ge go gu ha he hi ho ja jo ka ke ki ko la le li lo lu "
             "ma me mi mo mu na ne ni no nu pa pe pi po ra re ri ro ru sa se si so su ta te ti to tu va ve vi vo wa we wi "
             "ya yo za ze zo bra bro cra cri dra dri fla fle gla gri kra pla pre pri pro sta ste sti stro tra tri tro "
             "an ar el en er in is on or ul um ex ix ox").split()
LONG_TAIL = 30000


def long_tail_words(exclude) -> list:
    """Deterministic pseudo-words: the long tail of names, jargon and typos real history has."""
    rng = random.Random("long-tail")
    out, seen = [], set(exclude)
    while len(out) < LONG_TAIL:
        w = "".join(rng.choice(SYLLABLES) for _ in range(rng.choice((2, 3, 3, 4))))
        if w in seen or any(t in w for t in exclude):
            continue
        seen.add(w)
        out.append(w)
    return out


class Text:
    """Zipf-weighted filler plus templates that look like coding sessions."""

    def __init__(self, exclude=()):
        seen, self.vocab = set(), []
        for w in COMMON + TECH + long_tail_words(list(exclude)):
            if w not in seen:
                seen.add(w)
                self.vocab.append(w)
        self.cw = zipf_cum(len(self.vocab))

    def words(self, rng, k):
        return " ".join(rng.choices(self.vocab, cum_weights=self.cw, k=k))

    def code(self, rng, p: Project, n_lines: int) -> str:
        out = []
        while len(out) < n_lines:
            f, g, h = p.ident(rng), p.ident(rng), p.ident(rng)
            t, n = rng.choice(p.types), rng.choice(p.nouns)
            if p.lang == "py":
                out += [f"def {f}({n}: {t}, *, {rng.choice(TECH)}: int = {rng.randrange(1, 512)}) -> {rng.choice(p.types)}:",
                        f'    """{self.words(rng, 6).capitalize()}."""',
                        f"    if not {n}.{rng.choice(TECH)}:",
                        f"        raise {rng.choice(p.types)}Error(f\"missing {rng.choice(TECH)} for {{{n}.id}}\")",
                        f"    result = {g}({n}, offset={rng.randrange(0, 4096)})",
                        f"    return {h}(result)", ""]
            elif p.lang == "ts":
                out += [f"export async function {f}({n}: {t}, opts: {rng.choice(p.types)}Options = {{}}): Promise<{rng.choice(p.types)}> {{",
                        f"  const {rng.choice(TECH)} = await {g}({n}.id, {{ limit: {rng.randrange(1, 200)} }});",
                        f"  if (!{n}.{rng.choice(TECH)}) throw new Error(`{self.words(rng, 4)}: ${{{n}.id}}`);",
                        f"  return {h}({n}, opts);", "}", ""]
            elif p.lang == "rs":
                out += [f"pub fn {f}(&mut self, {n}: &{t}) -> Result<{rng.choice(p.types)}, {rng.choice(p.types)}Error> {{",
                        f"    let {rng.choice(TECH)} = self.{g}({n}.id)?;",
                        f"    if {n}.{rng.choice(TECH)}.is_empty() {{",
                        f"        return Err({rng.choice(p.types)}Error::{pascal([rng.choice(TECH)])});",
                        "    }", f"    Ok({h}({n}))", "}", ""]
            else:
                out += [f"func (s *{t}Service) {pascal([f]) if f[0].islower() else f}(ctx context.Context, {n} *{t}) error {{",
                        f"\tif err := s.{g}(ctx, {n}.ID); err != nil {{",
                        f"\t\treturn fmt.Errorf(\"{self.words(rng, 3)}: %w\", err)", "\t}",
                        f"\treturn s.{h}(ctx, {n})", "}", ""]
        return "\n".join(out[:n_lines])

    def stack(self, rng, p: Project, test_file: str) -> str:
        f, g, t = p.ident(rng), p.ident(rng), rng.choice(p.types)
        src = p.file(rng, absolute=False)
        if p.lang == "py":
            return (f"_____________________ test_{f} _____________________\n\n"
                    f"    def test_{f}():\n>       assert {g}(fixture) == expected\n"
                    f"E       AssertionError: assert {rng.randrange(1, 99)} == {rng.randrange(100, 999)}\n\n"
                    f"{test_file}:{rng.randrange(10, 400)}: AssertionError\n"
                    f"Traceback (most recent call last):\n  File \"{p.cwd}/{src}\", line {rng.randrange(10, 900)}, in {g}\n"
                    f"    return {f}(raw)\n{t}Error: {self.words(rng, 7)}")
        if p.lang == "ts":
            return (f" FAIL  {test_file} > {g}\nAssertionError: expected {rng.randrange(1, 99)} to equal {rng.randrange(100, 999)}\n"
                    f"    at {g} ({p.cwd}/{src}:{rng.randrange(10, 400)}:{rng.randrange(1, 80)})\n"
                    f"    at {f} ({p.cwd}/{test_file}:{rng.randrange(10, 200)}:{rng.randrange(1, 80)})\n"
                    f"TypeError: Cannot read properties of undefined (reading '{rng.choice(TECH)}')")
        if p.lang == "rs":
            return (f"---- {f} stdout ----\nthread '{f}' panicked at {src}:{rng.randrange(10, 900)}:{rng.randrange(1, 60)}:\n"
                    f"assertion `left == right` failed: {self.words(rng, 5)}\n  left: {rng.randrange(1, 99)}\n right: {rng.randrange(100, 999)}\n"
                    f"note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace\n\nfailures:\n    {f}")
        return (f"--- FAIL: Test{pascal([g]) if g[0].islower() else g} (0.{rng.randrange(10, 99)}s)\n"
                f"    {test_file.split('/')[-1]}:{rng.randrange(10, 400)}: {self.words(rng, 5)}: got {rng.randrange(1, 99)}, want {rng.randrange(100, 999)}\n"
                f"panic: runtime error: invalid memory address or nil pointer dereference\n"
                f"goroutine {rng.randrange(1, 200)} [running]:\n{p.name}/{src}:{rng.randrange(10, 400)} +0x{rng.randrange(16, 4095):x}\nFAIL")

    def test_output(self, rng, p: Project, test_file: str, ok: bool) -> str:
        n = rng.randrange(3, 220)
        secs = f"{rng.random() * 9 + 0.05:.2f}"
        if ok:
            return {
                "py": f"{'.' * min(n, 60)}\n{n} passed in {secs}s",
                "ts": f" ✓ {test_file} ({n} tests) {int(float(secs) * 1000)}ms\n\n Test Files  1 passed (1)\n      Tests  {n} passed ({n})\n   Duration  {secs}s",
                "rs": f"running {n} tests\n{''.join('test ' + p.ident(rng) + ' ... ok' + chr(10) for _ in range(min(n, 6)))}\ntest result: ok. {n} passed; 0 failed; 0 ignored; finished in {secs}s",
                "go": f"ok  \t{p.name}/{test_file.rsplit('/', 1)[0]}\t{secs}s",
            }[p.lang]
        fails = rng.randrange(1, 4)
        body = "\n\n".join(self.stack(rng, p, test_file) for _ in range(fails))
        tail = {
            "py": f"FAILED {test_file}::test_{p.ident(rng)} - AssertionError\n{fails} failed, {n} passed in {secs}s",
            "ts": f" Test Files  1 failed (1)\n      Tests  {fails} failed | {n} passed ({n + fails})",
            "rs": f"test result: FAILED. {n} passed; {fails} failed; 0 ignored; finished in {secs}s\nerror: test failed, to rerun pass `--lib`",
            "go": f"FAIL\t{p.name}/{test_file.rsplit('/', 1)[0]}\t{secs}s",
        }[p.lang]
        return f"{body}\n{tail}"

    def prompt(self, rng, p: Project) -> str:
        i, j, f, t = p.ident(rng), p.ident(rng), p.file(rng, absolute=False), rng.choice(p.types)
        n, w = rng.choice(p.nouns), rng.choice(TECH)
        tpl = rng.randrange(24)
        s = [
            f"why does {i} fail when the {n} {w} is empty?",
            f"add a test for {i} in {p.test_file(rng)}",
            f"refactor {i} to use {j} instead of the inline loop",
            f"the {n} {w} is slow on large inputs, can you profile {i}",
            f"{p.test_cmd(rng)} is failing on CI with a {t}Error, fix it",
            f"rename {i} to {j} everywhere and update the callers",
            f"can you explain how {f} handles {w} retries",
            f"implement {i} in {f}: it should {self.words(rng, 8)}",
            f"there's a race between {i} and {j} when two {n}s share a {w}",
            f"review the diff on {p.branch} and tell me what looks risky",
            f"move the {w} logic out of {f} into its own module",
            f"make {i} return a {t} instead of raising",
            f"fix the flaky test in {p.test_file(rng)}",
            f"{p.check_cmd(rng)} reports errors in {f}, clean them up",
            f"add {w} support to {i}, behind a flag",
            f"what's the difference between {i} and {j}?",
            f"write a migration that adds a {w}_{n} column and backfills it",
            f"the {n} page shows stale data after {i}, find out why",
            f"bump the {w} dependency and fix whatever breaks",
            f"document {i} and {j} in the README",
            f"let's handle the case where {n}.{w} is null in {i}",
            f"ok, now run the tests again",
            f"continue",
            f"looks good. commit it with a short message",
        ][tpl]
        if rng.random() < 0.25:
            s += "\n\n" + self.words(rng, rng.randrange(8, 40)).capitalize() + "."
        if rng.random() < 0.08:
            s += f"\n\n```\n{self.stack(rng, p, p.test_file(rng))}\n```"
        return s

    def thinking(self, rng, p: Project) -> str:
        i, f = p.ident(rng), p.file(rng, absolute=False)
        parts = [rng.choice([
            f"The user wants {i} fixed. I should read {f} first to see how it handles the {rng.choice(TECH)}.",
            f"Let me check where {i} is called. Probably from {p.ident(rng)}.",
            f"The failure is in {i}: the {rng.choice(TECH)} is computed before the {rng.choice(TECH)} is loaded.",
            f"I need to run the tests to confirm. {p.test_cmd(rng)} should be enough.",
            f"**Investigating {rng.choice(p.nouns)} {rng.choice(TECH)}**\n\nI'm looking at {f} to understand {i}.",
        ])]
        for _ in range(rng.randrange(0, 4)):
            parts.append(self.words(rng, rng.randrange(8, 30)).capitalize() + ".")
        return " ".join(parts)

    def reply(self, rng, p: Project, final: bool) -> str:
        i, f = p.ident(rng), p.file(rng, absolute=False)
        if not final:
            return rng.choice([
                f"Let me look at {f}.",
                f"I'll check how {i} is used before changing it.",
                f"Running the tests to see the current failure.",
                f"Now updating {i}.",
                f"The {rng.choice(TECH)} comes from {p.ident(rng)}; checking that next.",
            ])
        head = rng.choice([
            f"Fixed: {i} now checks the {rng.choice(TECH)} before reading the {rng.choice(p.nouns)}.",
            f"Done. `{i}` in `{f}` now delegates to `{p.ident(rng)}`, and the tests pass.",
            f"The bug was in `{i}`: it {self.words(rng, 8)}.",
            f"I changed {f} so that {i} {self.words(rng, 6)}.",
            f"Here's what I found about `{i}`:",
        ])
        paras = [head]
        if rng.random() < 0.6:
            paras.append("\n".join(f"- `{p.ident(rng)}`: {self.words(rng, rng.randrange(5, 15))}" for _ in range(rng.randrange(2, 5))))
        if rng.random() < 0.5:
            paras.append(self.words(rng, rng.randrange(15, 60)).capitalize() + ".")
        if rng.random() < 0.2:
            paras.append(f"```{p.lang}\n{self.code(rng, p, rng.randrange(3, 10))}\n```")
        return "\n\n".join(paras)



# ---------------------------------------------------------------------------
# Harness-neutral model
# ---------------------------------------------------------------------------

class Tool:
    __slots__ = ("op", "path", "old", "new", "content", "cmd", "pattern", "result", "is_error", "exit", "desc", "sub")

    def __init__(self, op, path="", old="", new="", content="", cmd="", pattern="", result=None,
                 is_error=False, exit=0, desc="", sub=None):
        self.op, self.path, self.old, self.new, self.content = op, path, old, new, content
        self.cmd, self.pattern, self.result, self.is_error, self.exit = cmd, pattern, result, is_error, exit
        self.desc, self.sub = desc, sub


class Step:
    __slots__ = ("ts", "thinking", "reply", "tool")

    def __init__(self, ts, thinking="", reply="", tool=None):
        self.ts, self.thinking, self.reply, self.tool = ts, thinking, reply, tool

    def kinds(self):
        out = []
        if self.thinking:
            out.append("thinking")
        if self.reply:
            out.append("reply")
        if self.tool is not None:
            out.append("tool_call")
            if self.tool.result is not None:
                out.append("tool_result")
        return out


class Turn:
    __slots__ = ("ts", "prompt", "steps")

    def __init__(self, ts, prompt, steps=None):
        self.ts, self.prompt, self.steps = ts, prompt, steps or []

    def kinds(self):
        out = ["prompt"]
        for s in self.steps:
            out += s.kinds()
        return out

    def end_ts(self):
        return self.steps[-1].ts + 1500 if self.steps else self.ts + 1000


class Session:
    def __init__(self, harness, sid, project: Project, start, title, turns=None, golden=None):
        self.harness, self.id, self.project, self.start, self.title = harness, sid, project, start, title
        self.turns = turns or []
        self.golden = golden          # golden key or None
        self.flags = {}               # harness-specific variant switches
        self.decoys = {}              # where -> decoy term (golden sessions only)
        self.subagents = []           # (sub session id, Session) written as decoys

    def end(self):
        return self.turns[-1].end_ts() if self.turns else self.start

    def n_events(self):
        return sum(len(t.kinds()) for t in self.turns)


def rid(rng, n, alphabet="0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"):
    return "".join(rng.choices(alphabet, k=n))


def uuid4(rng) -> str:
    return str(uuid.UUID(int=rng.getrandbits(128), version=4))


def uuid7(rng, ms) -> str:
    v = (ms & ((1 << 48) - 1)) << 80 | 0x7 << 76 | rng.getrandbits(12) << 64 | 0b10 << 62 | rng.getrandbits(62)
    return str(uuid.UUID(int=v))


def make_tool(rng, p: Project, op=None) -> Tool:
    op = op or rng.choices(["read", "bash", "edit", "grep", "write", "glob"], cum_weights=[30, 60, 80, 90, 95, 100])[0]
    if op == "read":
        path = p.file(rng)
        if rng.random() < 0.03:
            return Tool("read", path=path + ".bak", result="File does not exist.", is_error=True)
        return Tool("read", path=path, result=TEXT.code(rng, p, rng.randrange(12, 70)))
    if op == "edit":
        path = p.file(rng)
        return Tool("edit", path=path, old=TEXT.code(rng, p, rng.randrange(1, 5)), new=TEXT.code(rng, p, rng.randrange(1, 8)),
                    result=f"The file {path} has been updated.")
    if op == "write":
        path = f"{p.cwd}/{p.test_file(rng)}" if rng.random() < 0.6 else p.file(rng)
        return Tool("write", path=path, content=TEXT.code(rng, p, rng.randrange(10, 50)), result=f"File created successfully at: {path}")
    if op == "grep":
        pat = p.ident(rng)
        hits = "\n".join(f"{p.file(rng, absolute=False)}:{rng.randrange(1, 900)}:    {TEXT.code(rng, p, 1).strip() or pat}" for _ in range(rng.randrange(1, 9)))
        return Tool("grep", pattern=pat, path=f"{p.cwd}/{p.pkg}", result=hits)
    if op == "glob":
        pat = rng.choice(["**/*.py", "src/**/*.ts", "**/*_test.go", "src/**/*.rs", "tests/**"])
        return Tool("glob", pattern=pat, result="\n".join(p.file(rng) for _ in range(rng.randrange(1, 8))))
    # bash
    r = rng.random()
    if r < 0.55:
        tf = p.test_file(rng)
        cmd = p.test_cmd(rng, tf)
        ok = rng.random() > 0.3
        return Tool("bash", cmd=cmd, desc="Run tests", result=TEXT.test_output(rng, p, tf, ok), is_error=not ok, exit=0 if ok else 1)
    if r < 0.75:
        cmd = p.check_cmd(rng)
        ok = rng.random() > 0.25
        out = "" if ok else "\n".join(f"{p.file(rng, absolute=False)}:{rng.randrange(1, 500)}:{rng.randrange(1, 80)}: {TEXT.words(rng, 6)}" for _ in range(rng.randrange(1, 6)))
        return Tool("bash", cmd=cmd, desc="Lint and type-check", result=out or "All checks passed!", is_error=not ok, exit=0 if ok else 1)
    cmd = rng.choice([
        "git status --short", "git diff --stat", "git log --oneline -8", f"rg -n \"{p.ident(rng)}\" {p.pkg}",
        f"ls {p.pkg}", f"wc -l {p.file(rng, absolute=False)}", f"git add -A && git commit -m \"{rng.choice(VERBS)} {rng.choice(p.nouns)} {rng.choice(TECH)}\"",
    ])
    if cmd.startswith("git status"):
        out = "\n".join(f" M {p.file(rng, absolute=False)}" for _ in range(rng.randrange(1, 6)))
    elif cmd.startswith("git log"):
        out = "\n".join(f"{rng.getrandbits(28):07x} {rng.choice(VERBS)} {rng.choice(p.nouns)} {rng.choice(TECH)}" for _ in range(8))
    elif cmd.startswith("git commit") or cmd.startswith("git add"):
        out = f"[{p.branch} {rng.getrandbits(28):07x}] {cmd.split('-m ')[-1].strip(chr(34))}\n {rng.randrange(1, 9)} files changed, {rng.randrange(1, 300)} insertions(+), {rng.randrange(0, 120)} deletions(-)"
    else:
        out = "\n".join(p.file(rng, absolute=False) for _ in range(rng.randrange(1, 10)))
    return Tool("bash", cmd=cmd, desc="Inspect the repo", result=out)


SUBAGENT_HARNESSES = ("claude", "opencode", "antigravity")  # main agent calls a task tool


def gen_turn(rng, p: Project, ts: int, harness: str) -> Turn:
    turn = Turn(ts, TEXT.prompt(rng, p))
    n_tools = min(int(rng.expovariate(1 / 3.0)), 18)
    t = ts
    for _ in range(n_tools):
        t += rng.randrange(1500, 40000)
        op = "task" if harness in SUBAGENT_HARNESSES and rng.random() < 0.01 else None
        if op == "task":
            tool = Tool("task", desc=f"Explore {rng.choice(p.nouns)} {rng.choice(TECH)}",
                        content=f"Find every caller of {p.ident(rng)} and report which ones pass a {rng.choice(TECH)}.",
                        result=TEXT.reply(rng, p, True))
        else:
            tool = make_tool(rng, p)
        turn.steps.append(Step(t,
                               thinking=TEXT.thinking(rng, p) if rng.random() < 0.55 else "",
                               reply=TEXT.reply(rng, p, False) if rng.random() < 0.2 else "",
                               tool=tool))
    t += rng.randrange(1500, 30000)
    turn.steps.append(Step(t, thinking=TEXT.thinking(rng, p) if rng.random() < 0.35 else "", reply=TEXT.reply(rng, p, True)))
    return turn


def truncate_turn(turn: Turn, keep: int) -> None:
    """Keep the first `keep` events of a turn (keep >= 1: the prompt)."""
    left = keep - 1
    steps = []
    for s in turn.steps:
        if left <= 0:
            break
        ks = s.kinds()
        if len(ks) <= left:
            steps.append(s)
            left -= len(ks)
            continue
        # Cut inside the step: thinking, reply, tool_call, tool_result in that order.
        for k in reversed(ks[left:]):
            if k == "tool_result":
                s.tool.result = None
            elif k == "tool_call":
                s.tool = None
            elif k == "reply":
                s.reply = ""
            elif k == "thinking":
                s.thinking = ""
        steps.append(s)
        left = 0
    turn.steps = steps


def n_turns_sample(rng) -> int:
    r = rng.random()
    if r < 0.40:
        return rng.randint(1, 5)
    if r < 0.75:
        return rng.randint(6, 30)
    if r < 0.95:
        return rng.randint(31, 100)
    return rng.randint(101, 200)


def opencode_id(prefix: str, ms: int, rng, descending: bool) -> str:
    cur = ms * 0x1000 + rng.randrange(1, 0xfff)
    v = (~cur) & ((1 << 48) - 1) if descending else cur & ((1 << 48) - 1)
    return f"{prefix}_{v:012x}{rid(rng, 14)}"


def new_session_id(rng, harness, start) -> str:
    if harness == "codex":
        return uuid7(rng, start)
    if harness == "opencode":
        return opencode_id("ses", start, rng, True)
    return uuid4(rng)


def title_for(rng, p: Project, first_prompt: str) -> str:
    return rng.choice([
        f"{rng.choice(VERBS).capitalize()} {rng.choice(p.nouns)} {rng.choice(TECH)}",
        f"Fix {rng.choice(p.nouns)} {rng.choice(TECH)} handling",
        first_prompt.split("\n")[0][:60],
    ])


def set_flags(rng, s: Session) -> None:
    h, f = s.harness, s.flags
    if h == "claude":
        f.update(summary=rng.random() < 0.4, sidechain=rng.random() < 0.1, reminders=rng.random() < 0.5,
                 version=rng.choice(["2.0.76", "2.1.12", "2.1.310", "2.1.358"]), model=rng.choice(["claude-opus-4-5-20251101", "claude-sonnet-4-5-20250929"]))
        # 2.1.3xx writes api-request*, call-started, cost-state, tools-used, mode, atis-latch and ai-title
        # records, and an async subagent's <task-notification> as a system-originated user line.
        f.update(records=f["version"] >= "2.1.3", notify=rng.random() < 0.5)
    elif h == "codex":
        f.update(legacy=rng.random() < 0.7, ids=rng.random() < 0.6, phase=rng.random() < 0.75,
                 version=rng.choice(["0.98.0", "0.120.0", "0.160.0"]), model=rng.choice(["gpt-5.5-codex", "gpt-5.2-codex", "gpt-5.5"]))
    elif h == "opencode":
        # Most sessions come from a release (v1 tables in opencode.db); some from the v2 pre-release
        # (opencode-next.db), split into session_part or inline.
        f.update(inline=rng.random() < 0.25, provider=rng.choice([("anthropic", "claude-sonnet-4-5"), ("openai", "gpt-5.2"), ("opencode", "big-pickle")]),
                 v2=rng.random() < 0.2)
    else:
        f.update(linux=rng.random() < 0.5, artifacts=rng.random() < 0.4, sdk_hook=rng.random() < 0.1,
                 model=rng.choice(["gemini-4-carbon-high", "gemini-4-neon-high", "gemini-3-pro"]), cli=rng.random() < 0.05)
        # agy 1.6.x: run_command results carry `exit_code`; a failed command stays status DONE.
        f.update(v16=rng.random() < 0.5)


def gen_sessions(rng, harness: str, projects, budget: int, end: int):
    out = []
    lo = end - SPAN_DAYS * 86400_000
    while budget > 0:
        p = rng.choices(projects, cum_weights=zipf_cum(len(projects), 0.8))[0]
        start = rng.randrange(lo, end - 3600_000)
        n = n_turns_sample(rng)
        turns, t = [], start
        for _ in range(n):
            if budget <= 0:
                break
            turn = gen_turn(rng, p, t, harness)
            k = len(turn.kinds())
            if k > budget:
                truncate_turn(turn, budget)
                k = budget
            budget -= k
            turns.append(turn)
            t = turn.end_ts() + rng.randrange(20_000, 1_800_000)
        s = Session(harness, new_session_id(rng, harness, start), p, start, title_for(rng, p, turns[0].prompt), turns)
        set_flags(rng, s)
        # Subagent conversations behind task tools: decoys, never indexed.
        for turn in turns:
            for st in turn.steps:
                if st.tool is not None and st.tool.op == "task":
                    sub = Session(harness, new_session_id(rng, harness, st.ts), p, st.ts, "", [gen_turn(rng, p, st.ts + 500, "codex")])
                    sub.turns[0].prompt = st.tool.content
                    set_flags(rng, sub)
                    st.tool.sub = sub
        if harness == "codex" and rng.random() < 0.03:
            sub = Session(harness, uuid7(rng, start + 60_000), p, start + 60_000, "", [gen_turn(rng, p, start + 60_000, "codex")])
            set_flags(rng, sub)
            s.subagents.append(sub)
        out.append(s)
    return out


# ---------------------------------------------------------------------------
# Golden sessions: fixed content, IDs and terms (independent of --seed and --events)
# ---------------------------------------------------------------------------

GOLDEN_TERMS = {
    "claude": {"prompt": "vexmorrow", "thinking": "drallibex", "reply": "quintarelle", "tool_call": "morblesque", "tool_result": "zantheroid"},
    "codex": {"prompt": "plombitude", "thinking": "skerravine", "reply": "thrunkadel", "tool_call": "gulvaspar", "tool_result": "wexendrite"},
    "opencode": {"prompt": "brindlewock", "thinking": "frazzlemote", "reply": "glimmerquat", "tool_call": "snorvelith", "tool_result": "cradlebunk"},
    "antigravity": {"prompt": "yarpentine", "thinking": "oxbellium", "reply": "trundlevex", "tool_call": "quaffleroy", "tool_result": "zibberant"},
}
GOLDEN_SHARED = "hollowbriar"
GOLDEN_DECOYS = {
    "claude": {"system_reminder": "plinthquor", "sidechain": "wobbleskite", "subagent_file": "gnarlpith",
               "legacy_agent_file": "spindrooke", "meta_line": "crumplevat", "task_notification": "bramblequist",
               "api_request_blob": "snarfletide"},
    "codex": {"developer_message": "trelliswamp", "environment_context": "voxelbraid", "subagent_rollout": "murgleflint"},
    "opencode": {"subagent_session": "quillborrow", "synthetic_part": "dandertome", "compaction_summary": "flummoxite"},
    "antigravity": {"additional_metadata": "plovercask", "system_message": "grizzleform", "subagent_conversation": "wombleflax",
                    "backup_only_conversation": "snickerbane", "sdk_hook": "tarnquibble"},
}
GOLDEN_IDS = {
    "claude": ("c0de0a01-5eed-4a11-8b00-000000000001", "c0de0b02-5eed-4a11-8b00-000000000002"),
    "codex": ("0199aa01-5eed-7a11-8b00-000000000001", "0199bb02-5eed-7a11-8b00-000000000002"),
    "opencode": ("ses_f00d0a000001GoldenSessionA", "ses_f00d0b000002GoldenSessionB"),
    "antigravity": ("a9a90a01-5eed-4a11-8b00-000000000001", "a9a90b02-5eed-4a11-8b00-000000000002"),
}
GOLDEN_K = 5
GOLDEN_ALL_TERMS = [t for d in GOLDEN_TERMS.values() for t in d.values()] + [GOLDEN_SHARED] + \
    [t for d in GOLDEN_DECOYS.values() for t in d.values()]
TEXT = Text(GOLDEN_ALL_TERMS)


def golden_sessions(harness: str, end: int):
    rng = random.Random(f"golden:{harness}")
    p = Project("payments-api", random.Random("golden:project"))
    T = GOLDEN_TERMS[harness]
    gpath = f"{p.cwd}/internal/ledger/reconcile_{harness}_golden.go"
    other = f"{p.cwd}/internal/ledger/ledger.go"
    cmd = f"go test ./internal/ledger/ -run TestReconcileSplitBatch -count=1"
    fail_out = (f"--- FAIL: TestReconcileSplitBatch (0.04s)\n    reconcile_test.go:88: {T['tool_result']} entry dropped: got 3, want 4\n"
                f"FAIL\nFAIL\t{p.name}/internal/ledger\t0.212s")
    pass_out = f"ok  \t{p.name}/internal/ledger\t0.198s"

    def edit(i, extra=""):
        return Tool("edit", path=gpath, old=f"\tif batch.Split {{\n\t\treturn nil // edit {i}\n\t}}",
                    new=f"\tif batch.Split {{\n\t\treturn r.mergeSplit(batch) // edit {i}{extra}\n\t}}",
                    result=f"The file {gpath} has been updated.")

    a0 = end - 2 * 86400_000 + 10 * 3600_000
    t = [a0 + i * 180_000 for i in range(5)]
    A = [
        Turn(t[0], f"the ledger reconciler drops {T['prompt']} entries when the settlement batch is split, can you look", [
            Step(t[0] + 5000, thinking="I should read the ledger first to see how split batches are merged.",
                 tool=Tool("read", path=other, result=TEXT.code(rng, p, 24))),
            Step(t[0] + 10000, reply="The reconciler returns early for split batches, so the second half is never merged."),
        ]),
        Turn(t[1], "go ahead and fix it in the reconciler", [
            Step(t[1] + 5000, thinking=f"Merge the split halves before reconciling; the {T['thinking']} case needs both halves.", tool=edit(1)),
            Step(t[1] + 10000, reply=f"Split batches are now merged before reconciling, which also covers the {T['reply']} case."),
        ]),
        Turn(t[2], "run the ledger tests", [
            Step(t[2] + 5000, tool=Tool("bash", cmd=cmd, desc="Run ledger tests", result=fail_out, is_error=True, exit=1)),
            Step(t[2] + 10000, thinking="The merge drops the last entry; the loop bound is off by one.", tool=edit(2)),
            Step(t[2] + 15000, tool=Tool("bash", cmd=cmd, desc="Run ledger tests", result=pass_out)),
            Step(t[2] + 20000, reply="The off-by-one in the merge loop is fixed and TestReconcileSplitBatch passes."),
        ]),
        Turn(t[3], "also guard the zero-amount case", [
            Step(t[3] + 5000, reply="Adding the guard.", tool=edit(3, f" // skip {T['tool_call']} zero amounts")),
            Step(t[3] + 10000, reply="Zero-amount entries are skipped before the merge."),
        ]),
        Turn(t[4], "thanks, commit it", [
            Step(t[4] + 5000, tool=Tool("bash", cmd="git add -A && git commit -m \"ledger: merge split batches\"", desc="Commit",
                                        result=f"[main 4be1f00] ledger: merge split batches\n 2 files changed, 14 insertions(+), 3 deletions(-)")),
            Step(t[4] + 10000, reply="Committed as 4be1f00."),
        ]),
    ]
    b0 = end - 86400_000 + 9 * 3600_000
    u = [b0 + i * 240_000 for i in range(3)]
    B = [
        Turn(u[0], f"quick question about the {GOLDEN_SHARED} rollout flag: where is it read?", [
            Step(u[0] + 5000, tool=Tool("grep", pattern="rolloutFlag", path=f"{p.cwd}/internal",
                                        result="internal/ledger/flags.go:12:\trolloutFlag := cfg.Bool(\"ledger.rollout\")")),
            Step(u[0] + 10000, reply="It is read once in internal/ledger/flags.go when the config loads."),
        ]),
        Turn(u[1], "rename it to mergeSplitEnabled and use it in the reconciler", [
            Step(u[1] + 5000, tool=edit(4)),
            Step(u[1] + 10000, tool=edit(5)),
            Step(u[1] + 15000, reply="Renamed, and the reconciler now checks mergeSplitEnabled."),
        ]),
        Turn(u[2], "ok", [Step(u[2] + 5000, reply="Anything else?")]),
    ]
    ida, idb = GOLDEN_IDS[harness]
    sa = Session(harness, ida, p, a0, "Fix ledger reconciler split batches", A, golden="A")
    sb = Session(harness, idb, p, b0, "Rename ledger rollout flag", B, golden="B")
    for s in (sa, sb):
        set_flags(random.Random(f"golden-flags:{harness}:{s.golden}"), s)
    # Pin variants so golden sessions are written the same way every time.
    if harness == "claude":
        sa.flags.update(summary=True, sidechain=True, reminders=False, version="2.1.358", records=True, notify=True)
        sb.flags.update(summary=False, sidechain=False, reminders=False, version="2.1.12", records=False, notify=False)
    elif harness == "codex":
        sa.flags.update(legacy=True, ids=True, phase=True)
        sb.flags.update(legacy=False, ids=False, phase=False)
    elif harness == "opencode":
        sa.flags.update(v2=False, inline=False)
        sb.flags.update(v2=True, inline=True)
    else:
        sa.flags.update(linux=True, artifacts=True, sdk_hook=True, cli=False, v16=True)
        sb.flags.update(linux=False, artifacts=False, sdk_hook=False, cli=False, v16=False)
    sa.decoys = dict(GOLDEN_DECOYS[harness])
    sub_turn = Turn(a0 + 60_000, f"List the callers of mergeSplit; mention {GOLDEN_DECOYS[harness].get('subagent_file') or GOLDEN_DECOYS[harness].get('subagent_rollout') or GOLDEN_DECOYS[harness].get('subagent_session') or GOLDEN_DECOYS[harness].get('subagent_conversation')}.",
                    [Step(a0 + 65_000, reply="mergeSplit is called from reconcile.go only.")])
    sub = Session(harness, GOLDEN_SUB_IDS[harness], p, a0 + 60_000, "", [sub_turn])
    set_flags(random.Random(f"golden-sub:{harness}"), sub)
    sa.subagents.append(sub)
    return [sa, sb], {"path": gpath, "match": gpath.rsplit("/", 1)[1], "command": cmd}


GOLDEN_SUB_IDS = {"claude": "agent-9f1c2b7d", "codex": "0199aa01-5eed-7a11-8b00-0000000000f1",
                  "opencode": "ses_f00d0a0000f1GoldenSubagent", "antigravity": "a9a90af1-5eed-4a11-8b00-0000000000f1"}
# Decoys written into subagent sessions: present only when a tool includes subagents. For each,
# the child session ThreadHop files it under (Claude: the agent ID without `agent-`).
GOLDEN_SUB_WHERE = {"subagent_file": "9f1c2b7d", "legacy_agent_file": "5eedc0de", "subagent_rollout": GOLDEN_SUB_IDS["codex"],
                    "subagent_session": GOLDEN_SUB_IDS["opencode"], "subagent_conversation": GOLDEN_SUB_IDS["antigravity"]}


def golden_manifest(sessions_by_h, extras, end_iso):
    terms, shared, paths, fails, sessions, absent = [], [], [], [], [], []
    children, sub_terms = [], []
    for h, sess in sessions_by_h.items():
        T = GOLDEN_TERMS[h]
        edits = []
        cmd = extras[h]["command"]
        runs = []
        for s in sess:
            sessions.append({"harness": h, "key": s.golden, "id": s.id, "cwd": s.project.cwd, "title": s.title,
                             "started_at": iso_ms(s.start), "turns": [{"n": i + 1, "kinds": t.kinds()} for i, t in enumerate(s.turns)]})
            for ti, turn in enumerate(s.turns, 1):
                n = 1
                blobs = [("prompt", turn.prompt, None)]
                for st in turn.steps:
                    if st.thinking:
                        blobs.append(("thinking", st.thinking, st))
                    if st.reply:
                        blobs.append(("reply", st.reply, st))
                    if st.tool is not None:
                        tl = st.tool
                        blobs.append(("tool_call", " ".join([tl.path, tl.old, tl.new, tl.cmd, tl.pattern, tl.content]), st))
                        if tl.result is not None:
                            blobs.append(("tool_result", tl.result, st))
                for n, (kind, text, st) in enumerate(blobs, 1):
                    pos = {"harness": h, "session": s.id, "turn": ti, "event": n, "kind": kind}
                    for k, term in T.items():
                        if term in text:
                            terms.append({"term": term, **pos})
                    if GOLDEN_SHARED in text:
                        shared.append(pos)
                    if kind == "tool_call" and st.tool.path == extras[h]["path"]:
                        edits.append({**pos, "tool_op": st.tool.op})
                    if kind == "tool_call" and st.tool.cmd == cmd:
                        runs.append((pos, st.tool.is_error))
        paths.append({"harness": h, "path": extras[h]["path"], "match": extras[h]["match"], "k": len(edits), "calls": edits})
        assert len(edits) == GOLDEN_K
        (fp, fe), (pp, pe) = runs
        assert fe and not pe
        fails.append({"harness": h, "command": cmd, "session": fp["session"], "turn": fp["turn"],
                      "fail": {"call": fp["event"], "result": fp["event"] + 1, "is_error": True},
                      "pass": {"call": pp["event"], "result": pp["event"] + 1, "is_error": False},
                      "error_signal": {"claude": "tool_result.is_error=true", "codex": "output text 'Process exited with code 1' (no structured flag)",
                                       "opencode": "v1 bash part state.status='completed' with metadata.exit=1",
                                       "antigravity": "agy 1.6 GENERIC exit_code=1 with status='DONE'"}[h]})
        for where, term in GOLDEN_DECOYS[h].items():
            if where in GOLDEN_SUB_WHERE:
                # One turn: the delegated task (holding the term) and one reply. Spawned during
                # turn 1 of golden session A, by no linked tool call.
                cid = GOLDEN_SUB_WHERE[where]
                children.append({"harness": h, "id": cid, "parent": GOLDEN_IDS[h][0], "parent_turn": 1, "where": where,
                                 "turns": [{"n": 1, "kinds": ["prompt", "reply"]}]})
                sub_terms.append({"term": term, "harness": h, "where": where, "session": cid, "turn": 1, "event": 1, "kind": "prompt"})
            else:
                absent.append({"term": term, "harness": h, "where": where})
    return {
        "version": 1,
        "end": end_iso,
        "note": "Positions use ThreadHop addresses: turn and event numbers count from 1, e1 is the prompt. "
                "Every term occurs in exactly one main-agent event; absent_terms occur only in content ThreadHop must skip; "
                "subagent_terms occur only in child_sessions, which tools search only at depth=deep.",
        "sessions": sessions,
        "terms": terms,
        "shared_terms": [{"term": GOLDEN_SHARED, "hits": shared}],
        "edited_paths": paths,
        "fail_then_pass": fails,
        "absent_terms": absent,
        "child_sessions": children,
        "subagent_terms": sub_terms,
    }


# ---------------------------------------------------------------------------
# Claude Code: ~/.claude/projects/<slug>/<session>.jsonl
# ---------------------------------------------------------------------------

def claude_slug(cwd: str) -> str:
    return cwd.replace("/", "-").replace(".", "-").replace("_", "-")


def numbered(text: str) -> str:
    return "\n".join(f"{i:>6}\t{line}" for i, line in enumerate(text.split("\n"), 1))


def claude_lines(s: Session, rng, agent_id: str = "") -> list:
    f, p = s.flags, s.project
    out = []
    state = {"prev": None}
    side = bool(agent_id)

    def emit(typ, message, ts, **extra):
        u = uuid4(rng)
        rec = {"parentUuid": state["prev"], "isSidechain": side, "userType": "external", "cwd": p.cwd, "sessionId": s.id,
               "version": f["version"], "gitBranch": p.branch}
        if agent_id:
            rec["agentId"] = agent_id
        rec["type"] = typ
        rec["message"] = message
        rec.update(extra)
        rec["uuid"] = u
        rec["timestamp"] = iso_ms(ts)
        out.append(jl(rec))
        state["prev"] = u
        return u

    def assistant(mid, req, block, ts):
        msg = {"id": mid, "type": "message", "role": "assistant", "model": f["model"], "content": [block],
               "stop_reason": "tool_use" if block["type"] == "tool_use" else None, "stop_sequence": None,
               "usage": {"input_tokens": rng.randrange(3, 40), "cache_creation_input_tokens": rng.randrange(0, 4000),
                         "cache_read_input_tokens": rng.randrange(10000, 90000), "output_tokens": rng.randrange(20, 900),
                         "service_tier": "standard"}}
        emit("assistant", msg, ts, requestId="req_011C" + rid(rng, 18))

    def sidechain_decoy(term, ts):
        u = uuid4(rng)
        out.append(jl({"parentUuid": state["prev"], "isSidechain": True, "userType": "external", "cwd": p.cwd, "sessionId": s.id,
                       "version": f["version"], "gitBranch": p.branch, "type": "assistant",
                       "message": {"id": "msg_01" + rid(rng, 22), "type": "message", "role": "assistant", "model": f["model"],
                                   "content": [{"type": "text", "text": f"Sidechain note: {term} {TEXT.words(rng, 8)}"}],
                                   "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 4, "output_tokens": 30}},
                       "uuid": u, "timestamp": iso_ms(ts)}))

    records = f.get("records")

    def record(typ, **fields):
        out.append(jl({"type": typ, **fields, "sessionId": s.id}))

    if records and not side:
        record("mode", mode="normal")
        record("atis-latch", atis="")
    for ti, turn in enumerate(s.turns, 1):
        if records and not side:
            out.append(jl({"type": "queue-operation", "operation": "enqueue", "timestamp": iso_ms(turn.ts - 5), "sessionId": s.id, "content": turn.prompt}))
            if ti == 1:
                record("api-request-route", provider="firstParty", credential="oauth")
                record("api-request-shape", shapeHash=rid(rng, 64, "0123456789abcdef"), timestamp=iso_ms(turn.ts),
                       version=f["version"], shape={"system": [{"type": "text", "text": "You are Claude Code."}], "tools": ["Bash", "Read", "Edit"]})
        if not side and rng.random() < 0.3:
            out.append(jl({"type": "file-history-snapshot", "messageId": uuid4(rng),
                           "snapshot": {"messageId": uuid4(rng), "trackedFileBackups": {}, "timestamp": iso_ms(turn.ts)}, "isSnapshotUpdate": False}))
        reminder = ""
        if s.decoys.get("system_reminder") and ti == len(s.turns):
            reminder = f"<system-reminder>\nThe user opened {s.decoys['system_reminder']}.md in the IDE.\n</system-reminder>"
        elif f.get("reminders") and rng.random() < 0.3:
            reminder = f"<system-reminder>\nThe user opened the file {p.file(rng)} in the IDE. {TEXT.words(rng, 10)}\n</system-reminder>"
        if s.decoys.get("meta_line") and ti == len(s.turns):
            emit("user", {"role": "user", "content": f"Caveat: The messages below were generated by the user while running local commands ({s.decoys['meta_line']})."},
                 turn.ts - 500, isMeta=True)
        if reminder:
            content = [{"type": "text", "text": turn.prompt}, {"type": "text", "text": reminder}]
        elif rng.random() < 0.5:
            content = turn.prompt
        else:
            content = [{"type": "text", "text": turn.prompt}]
        emit("user", {"role": "user", "content": content}, turn.ts)
        for si, st in enumerate(turn.steps):
            mid, req, ts = "msg_01" + rid(rng, 22), None, st.ts
            if records and not side:
                blob = s.decoys.get("api_request_blob") if ti == 1 and si == 0 else None
                rq = uuid4(rng)
                record("api-request", id=rq, timestamp=iso_ms(ts - 100), version=f["version"], querySource="repl_main_thread",
                       params={"model": f["model"], "max_tokens": 32000})
                record("api-request-blob", hash=rid(rng, 64, "0123456789abcdef"),
                       message={"role": "user", "content": [{"type": "text", "text": f"<system-reminder>\nContext for the request. {blob or TEXT.words(rng, 6)}\n</system-reminder>"}]})
            if st.thinking:
                assistant(mid, req, {"type": "thinking", "thinking": st.thinking, "signature": "Eq" + rid(rng, 120)}, ts)
                ts += 400
            if st.reply:
                parts = st.reply.split("\n\n")
                if len(parts) > 1 and rng.random() < 0.5:
                    cut = rng.randrange(1, len(parts))
                    chunks = ["\n\n".join(parts[:cut]), "\n\n".join(parts[cut:])]
                else:
                    chunks = [st.reply]
                for ch in chunks:
                    assistant(mid, req, {"type": "text", "text": ch}, ts)
                    ts += 300
            if s.decoys.get("sidechain") and ti == 1 and si == 0:
                sidechain_decoy(s.decoys["sidechain"], ts)
            elif f.get("sidechain") and not side and rng.random() < 0.05:
                sidechain_decoy(TEXT.words(rng, 3), ts)
            tl = st.tool
            if tl is None:
                continue
            tid = "toolu_01" + rid(rng, 22)
            name, inp, tur = claude_tool(tl, p, rng)
            assistant(mid, req, {"type": "tool_use", "id": tid, "name": name, "input": inp}, ts)
            if records and not side:
                record("call-started", timestamp=iso_ms(ts + 10), toolUseId=tid, name=name, input=inp)
                record("tools-used", tools=[name])
            ts += 800
            if tl.result is None:
                emit("user", {"role": "user", "content": [{"type": "text", "text": "[Request interrupted by user for tool use]"}]}, ts)
                continue
            text = numbered(tl.result) if tl.op == "read" and not tl.is_error else tl.result
            if tl.is_error:
                text = f"<tool_use_error>{tl.result}</tool_use_error>" if tl.op == "read" else f"Exit code {tl.exit}\n{tl.result}"
            block = {"tool_use_id": tid, "type": "tool_result", "content": text}
            if tl.is_error:
                block["is_error"] = True
            elif rng.random() < 0.2:
                block["content"] = [{"type": "text", "text": text}]
            emit("user", {"role": "user", "content": [block]}, ts, toolUseResult=(f"Error: {tl.result}" if tl.is_error else tur))
        if records and not side:
            record("cost-state", totalCostUSD=round(rng.random(), 4), totalAPIDuration=rng.randrange(500, 90000), totalLinesAdded=0, totalLinesRemoved=0)
            out.append(jl({"type": "last-prompt", "lastPrompt": turn.prompt, "leafUuid": state["prev"], "sessionId": s.id}))
            if ti == 1:
                record("ai-title", aiTitle=s.title or turn.prompt.split("\n")[0][:60])
            # An async subagent that finished after the turn: Claude Code writes its
            # notification as a user line the model answers, but nobody typed it.
            task = next((st.tool for st in turn.steps if st.tool is not None and st.tool.op == "task"), None)
            note = s.decoys.get("task_notification") if ti == 1 else None
            if note or (f.get("notify") and task is not None):
                aid = rid(rng, 17, "0123456789abcdef")
                result = f"Review done. {note}" if note else (task.result or TEXT.words(rng, 8))
                emit("user", {"role": "user", "content": f"<task-notification>\n<task-id>{aid}</task-id>\n<status>completed</status>\n"
                              f"<summary>Agent \"{(task.desc if task else 'Review')}\" finished</summary>\n<result>{result}</result>\n</task-notification>"},
                     turn.end_ts() + 10, origin={"kind": "task-notification", "producer": "session-task"}, promptSource="system",
                     turnOrigin="task_notification")
    return out


def claude_tool(tl: Tool, p: Project, rng):
    if tl.op == "read":
        return "Read", {"file_path": tl.path}, {"type": "text", "file": {"filePath": tl.path, "content": tl.result or "",
                                                                       "numLines": (tl.result or "").count("\n") + 1, "startLine": 1,
                                                                       "totalLines": (tl.result or "").count("\n") + 1}}
    if tl.op == "edit":
        return "Edit", {"file_path": tl.path, "old_string": tl.old, "new_string": tl.new}, {
            "filePath": tl.path, "oldString": tl.old, "newString": tl.new, "originalFile": None,
            "structuredPatch": [{"oldStart": 10, "oldLines": tl.old.count("\n") + 1, "newStart": 10, "newLines": tl.new.count("\n") + 1,
                                 "lines": ["-" + x for x in tl.old.split("\n")] + ["+" + x for x in tl.new.split("\n")]}],
            "userModified": False, "replaceAll": False}
    if tl.op == "write":
        return "Write", {"file_path": tl.path, "content": tl.content}, {"type": "create", "filePath": tl.path, "content": tl.content, "structuredPatch": []}
    if tl.op == "grep":
        return "Grep", {"pattern": tl.pattern, "path": tl.path, "output_mode": "content", "-n": True}, {
            "mode": "content", "numFiles": 0, "filenames": [], "content": tl.result, "numLines": (tl.result or "").count("\n") + 1}
    if tl.op == "glob":
        files = (tl.result or "").split("\n")
        return "Glob", {"pattern": tl.pattern}, {"filenames": files, "durationMs": rng.randrange(5, 90), "numFiles": len(files), "truncated": False}
    if tl.op == "task":
        res = {"status": "completed", "prompt": tl.content, "content": [{"type": "text", "text": tl.result or ""}], "totalDurationMs": rng.randrange(5000, 90000)}
        if tl.sub is not None:
            res.update(agentId=claude_agent_id(tl.sub)[6:], agentType="general-purpose")
        return "Task", {"description": tl.desc, "prompt": tl.content, "subagent_type": "general-purpose"}, res
    return "Bash", {"command": tl.cmd, "description": tl.desc}, {"stdout": tl.result, "stderr": "", "interrupted": False, "isImage": False}


def claude_agent_id(sub) -> str:
    """The `agent-<id>` file stem of a subagent: its own when it has one, else from its UUID."""
    if sub.id.startswith("agent-"):
        return sub.id
    return "agent-a" + sub.id.replace("-", "")[-16:]


def write_claude(home: str, sessions, rng, stats) -> None:
    root = os.path.join(home, ".claude", "projects")
    for s in sessions:
        d = os.path.join(root, claude_slug(s.project.cwd))
        os.makedirs(d, exist_ok=True)
        lines = claude_lines(s, rng)
        if s.flags.get("summary"):
            leaf = json.loads(lines[-1]).get("uuid", "")
            lines.insert(0, jl({"type": "summary", "summary": s.title, "leafUuid": leaf}))
        path = os.path.join(d, f"{s.id}.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        set_mtime(path, s.end())
        stats.file(path)
        subs = [st.tool.sub for t in s.turns for st in t.steps if st.tool is not None and st.tool.sub is not None]
        for sub in subs + s.subagents:
            aid = claude_agent_id(sub)
            sub.id = s.id  # subagent lines carry the parent's sessionId
            sd = os.path.join(d, s.id, "subagents")
            os.makedirs(sd, exist_ok=True)
            sp = os.path.join(sd, f"{aid}.jsonl")
            with open(sp, "w", encoding="utf-8") as fh:
                fh.writelines(claude_lines(sub, rng, agent_id=aid[6:]))
            stats.file(sp, decoy=True)
        if s.decoys.get("legacy_agent_file"):
            sp = os.path.join(d, "agent-5eedc0de.jsonl")
            sub = Session("claude", s.id, s.project, s.start, "", [Turn(s.start + 30_000, f"Summarize {s.decoys['legacy_agent_file']} usage",
                                                                         [Step(s.start + 35_000, reply="Nothing found.")])])
            sub.flags = dict(s.flags)
            with open(sp, "w", encoding="utf-8") as fh:
                fh.writelines(claude_lines(sub, rng, agent_id="5eedc0de"))
            stats.file(sp, decoy=True)


# ---------------------------------------------------------------------------
# Codex CLI: ~/.codex/sessions/YYYY/MM/DD/rollout-<local time>-<uuid>.jsonl
# ---------------------------------------------------------------------------

def codex_exec_output(rng, code: int, out: str) -> str:
    return (f"Chunk ID: {rng.getrandbits(24):06x}\nWall time: {rng.random() * 6:.4f} seconds\nProcess exited with code {code}\n"
            f"Original token count: {max(1, len(out) // 4)}\nOutput:\n{out}")


def codex_tool(tl: Tool, p: Project, rng):
    """(item type, name, arguments-or-input, output text)."""
    if tl.op in ("edit", "write"):
        if tl.op == "edit":
            body = "\n".join(["@@"] + ["-" + x for x in tl.old.split("\n")] + ["+" + x for x in tl.new.split("\n")])
            patch = f"*** Begin Patch\n*** Update File: {tl.path}\n{body}\n*** End Patch\n"
            out = f"Success. Updated the following files:\nM {tl.path}\n"
        else:
            body = "\n".join("+" + x for x in tl.content.split("\n"))
            patch = f"*** Begin Patch\n*** Add File: {tl.path}\n{body}\n*** End Patch\n"
            out = f"Success. Updated the following files:\nA {tl.path}\n"
        return "custom_tool_call", "apply_patch", patch, out
    rel = lambda path: path[len(p.cwd) + 1:] if path.startswith(p.cwd + "/") else path
    if tl.op == "read":
        cmd = f"sed -n '1,200p' {rel(tl.path)}"
        out = codex_exec_output(rng, 2, f"sed: {rel(tl.path)}: No such file or directory") if tl.is_error else codex_exec_output(rng, 0, tl.result or "")
    elif tl.op == "grep":
        cmd = f"rg -n \"{tl.pattern}\" {rel(tl.path)}"
        out = codex_exec_output(rng, 0, tl.result or "")
    elif tl.op == "glob":
        cmd = f"rg --files -g '{tl.pattern}'"
        out = codex_exec_output(rng, 0, tl.result or "")
    else:
        cmd = tl.cmd
        out = codex_exec_output(rng, tl.exit, tl.result or "")
    args = {"cmd": cmd, "workdir": p.cwd}
    if rng.random() < 0.3:
        args["yield_time_ms"] = 10000
    return "function_call", "exec_command", DUMPS(args), out


def codex_t0(s: Session) -> int:
    """session_meta time: just before the first turn (also the time in the file name)."""
    return min(s.start, s.turns[0].ts if s.turns else s.start) - 3000


def codex_lines(s: Session, rng, parent: str = "") -> list:
    f, p = s.flags, s.project
    out = []
    ordinal = [0]
    paginated = not f["legacy"]
    t0 = codex_t0(s)

    def emit(ts, typ, payload):
        rec = {"timestamp": iso_ms(ts)}
        if paginated:
            rec["ordinal"] = ordinal[0]
            ordinal[0] += 1
        rec["type"] = typ
        rec["payload"] = payload
        out.append(jl(rec))

    def item(ts, payload, prefix):
        if f["ids"]:
            payload = {"type": payload.pop("type"), "id": f"{prefix}_{rid(rng, 40, '0123456789abcdef')}", **payload}
        emit(ts, "response_item", payload)

    meta = {"session_id": parent or s.id, "id": s.id}
    if parent:
        meta["parent_thread_id"] = parent
    meta.update({"timestamp": iso_ms(t0), "cwd": p.cwd, "originator": "codex_cli_rs", "cli_version": f["version"]})
    if parent:
        meta["source"] = {"subagent": {"thread_spawn": {"parent_thread_id": parent, "depth": 1, "agent_nickname": "Hopper", "agent_role": "explorer"}}}
        meta["agent_nickname"] = "Hopper"
        meta["agent_role"] = "explorer"
    else:
        meta["source"] = "cli"
    meta["model_provider"] = "openai"
    meta["base_instructions"] = {"text": "You are Codex, a coding agent based on GPT-5. " + TEXT.words(rng, 30)}
    meta["history_mode"] = "legacy" if f["legacy"] else "paginated"
    meta["git"] = {"commit_hash": f"{rng.getrandbits(160):040x}", "branch": p.branch, "repository_url": f"git@github.com:dev/{p.name}.git"}
    emit(t0, "session_meta", meta)
    dev_text = "<permissions instructions>\nFilesystem sandboxing defines which files can be read or written. " + TEXT.words(rng, 20)
    if s.decoys.get("developer_message"):
        dev_text += f" ({s.decoys['developer_message']})"
    dev_text += "\n</permissions instructions>"
    item(t0 + 1, {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": dev_text}]}, "msg")
    env = f"<environment_context>\n  <cwd>{p.cwd}</cwd>\n  <shell>zsh</shell>\n"
    if s.decoys.get("environment_context"):
        env += f"  <note>{s.decoys['environment_context']}</note>\n"
    env += "</environment_context>"
    item(t0 + 2, {"type": "message", "role": "user", "content": [{"type": "input_text", "text": env}]}, "msg")
    model = f["model"]
    for turn in s.turns:
        tid = uuid7(rng, turn.ts)
        emit(turn.ts, "event_msg", {"type": "task_started", "turn_id": tid, "started_at": turn.ts // 1000, "model_context_window": 272000})
        emit(turn.ts + 1, "turn_context", {"turn_id": tid, "cwd": p.cwd, "approval_policy": "on-request",
                                           "sandbox_policy": {"type": "workspace-write", "network_access": False},
                                           "model": model, "effort": rng.choice(["medium", "high", "xhigh"]), "summary": "auto"})
        item(turn.ts + 2, {"type": "message", "role": "user", "content": [{"type": "input_text", "text": turn.prompt}]}, "msg")
        if f["legacy"]:
            emit(turn.ts + 3, "event_msg", {"type": "user_message", "message": turn.prompt, "images": [], "kind": "plain"})
        last_msg, aborted = "", False
        for si, st in enumerate(turn.steps):
            ts = st.ts
            final = si == len(turn.steps) - 1 and st.tool is None
            if st.thinking or rng.random() < 0.3:
                summary = [{"type": "summary_text", "text": st.thinking}] if st.thinking else []
                item(ts, {"type": "reasoning", "summary": summary, "content": None, "encrypted_content": "gAAAAAB" + rid(rng, rng.randrange(200, 900))}, "rs")
                if f["legacy"] and st.thinking:
                    emit(ts + 1, "event_msg", {"type": "agent_reasoning", "text": st.thinking})
                ts += 300
            if st.reply:
                payload = {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": st.reply}]}
                ev = {"type": "agent_message", "message": st.reply}
                if f["phase"]:
                    payload["phase"] = ev["phase"] = "final_answer" if final else "commentary"
                item(ts, payload, "msg")
                if f["legacy"]:
                    emit(ts + 1, "event_msg", ev)
                last_msg = st.reply
                ts += 300
            tl = st.tool
            if tl is None:
                continue
            kind, name, arg, output = codex_tool(tl, p, rng)
            cid = "call_" + rid(rng, 24)
            if kind == "custom_tool_call":
                item(ts, {"type": "custom_tool_call", "status": "completed", "call_id": cid, "name": name, "input": arg}, "ctc")
            else:
                item(ts, {"type": "function_call", "name": name, "arguments": arg, "call_id": cid}, "fc")
            if tl.result is None:
                aborted = True
                emit(ts + 500, "event_msg", {"type": "turn_aborted", "turn_id": tid, "reason": "interrupted"})
                break
            if kind == "custom_tool_call":
                emit(ts + 700, "response_item", {"type": "custom_tool_call_output", "call_id": cid, "output": output})
            else:
                # Codex stores a one-text-item output as a plain string (function_tool_response
                # in codex-rs core/src/tools/context.rs); only multi-item outputs are arrays.
                emit(ts + 700, "response_item", {"type": "function_call_output", "call_id": cid, "output": output})
            if rng.random() < 0.5:
                inp = rng.randrange(8000, 200000)
                emit(ts + 710, "event_msg", {"type": "token_count", "info": {
                    "total_token_usage": {"input_tokens": inp, "cached_input_tokens": inp - 2000, "output_tokens": rng.randrange(50, 3000),
                                          "reasoning_output_tokens": rng.randrange(0, 2000), "total_tokens": inp + 3000},
                    "last_token_usage": {"input_tokens": rng.randrange(1000, 9000), "cached_input_tokens": 0, "output_tokens": rng.randrange(10, 900),
                                         "reasoning_output_tokens": 0, "total_tokens": rng.randrange(1000, 9000)},
                    "model_context_window": 272000}, "rate_limits": None})
        if not aborted:
            emit(turn.end_ts(), "event_msg", {"type": "task_complete", "turn_id": tid, "last_agent_message": last_msg or None,
                                              "completed_at": turn.end_ts() // 1000})
    return out


def write_codex(home: str, sessions, rng, stats) -> None:
    root = os.path.join(home, ".codex", "sessions")

    def put(s, lines, decoy=False):
        d = dt.datetime.fromtimestamp(codex_t0(s) // 1000, dt.timezone.utc)
        dd = os.path.join(root, f"{d:%Y}", f"{d:%m}", f"{d:%d}")
        os.makedirs(dd, exist_ok=True)
        path = os.path.join(dd, f"rollout-{d:%Y-%m-%dT%H-%M-%S}-{s.id}.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(lines)
        set_mtime(path, s.end())
        stats.file(path, decoy=decoy)

    for s in sessions:
        put(s, codex_lines(s, rng))
        for sub in s.subagents:
            put(sub, codex_lines(sub, rng, parent=s.id), decoy=True)


# ---------------------------------------------------------------------------
# OpenCode v2: ~/.local/share/opencode/opencode.db (WAL)
# DDL copied from anomalyco/opencode dev @ 01ee7cf7 packages/core/src/database/schema.gen.ts
# ---------------------------------------------------------------------------

# OpenCode releases (1.18 to 1.19.6, and the dev npm channel): `session`, `message` and `part`
# from packages/core/src/session/sql.ts @ v1.19.6, as the real opencode.db has them.
# `session_message` exists there too but stays empty.
OPENCODE_V1_DDL = [
    """CREATE TABLE `project` (
  `id` text PRIMARY KEY,
  `worktree` text NOT NULL,
  `vcs` text,
  `name` text,
  `icon_url` text,
  `icon_url_override` text,
  `icon_color` text,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `time_initialized` integer,
  `sandboxes` text NOT NULL,
  `commands` text
)""",
    """CREATE TABLE `session` (
  `id` text PRIMARY KEY,
  `project_id` text NOT NULL,
  `workspace_id` text,
  `parent_id` text,
  `slug` text NOT NULL,
  `directory` text NOT NULL,
  `path` text,
  `title` text NOT NULL,
  `version` text NOT NULL,
  `share_url` text,
  `summary_additions` integer,
  `summary_deletions` integer,
  `summary_files` integer,
  `summary_diffs` text,
  `metadata` text,
  `cost` real DEFAULT 0 NOT NULL,
  `tokens_input` integer DEFAULT 0 NOT NULL,
  `tokens_output` integer DEFAULT 0 NOT NULL,
  `tokens_reasoning` integer DEFAULT 0 NOT NULL,
  `tokens_cache_read` integer DEFAULT 0 NOT NULL,
  `tokens_cache_write` integer DEFAULT 0 NOT NULL,
  `revert` text,
  `permission` text,
  `agent` text,
  `model` text,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `time_compacting` integer,
  `time_archived` integer,
  CONSTRAINT `fk_session_project_id_project_id_fk` FOREIGN KEY (`project_id`) REFERENCES `project`(`id`) ON DELETE CASCADE
)""",
    """CREATE TABLE `message` (
  `id` text PRIMARY KEY,
  `session_id` text NOT NULL,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `data` text NOT NULL,
  CONSTRAINT `fk_message_session_id_session_id_fk` FOREIGN KEY (`session_id`) REFERENCES `session`(`id`) ON DELETE CASCADE
)""",
    """CREATE TABLE `part` (
  `id` text PRIMARY KEY,
  `message_id` text NOT NULL,
  `session_id` text NOT NULL,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `data` text NOT NULL,
  CONSTRAINT `fk_part_message_id_message_id_fk` FOREIGN KEY (`message_id`) REFERENCES `message`(`id`) ON DELETE CASCADE
)""",
    """CREATE TABLE `session_message` (
  `id` text PRIMARY KEY,
  `session_id` text NOT NULL,
  `type` text NOT NULL,
  `seq` integer NOT NULL,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `data` text NOT NULL,
  CONSTRAINT `fk_session_message_session_id_session_id_fk` FOREIGN KEY (`session_id`) REFERENCES `session`(`id`) ON DELETE CASCADE
)""",
    "CREATE INDEX `message_session_time_created_id_idx` ON `message` (`session_id`,`time_created`,`id`)",
    "CREATE INDEX `part_message_id_id_idx` ON `part` (`message_id`,`id`)",
    "CREATE INDEX `part_session_idx` ON `part` (`session_id`)",
    "CREATE UNIQUE INDEX `session_message_session_seq_idx` ON `session_message` (`session_id`,`seq`)",
    "CREATE INDEX `session_parent_idx` ON `session` (`parent_id`)",
    "CREATE INDEX `session_project_idx` ON `session` (`project_id`)",
    "CREATE INDEX `session_workspace_idx` ON `session` (`workspace_id`)",
]

# The v2 layout (`v2` branch, unreleased `dev`, pre-release `opencode-next.db`).
OPENCODE_DDL = [
    """CREATE TABLE `project` (
  `id` text PRIMARY KEY,
  `worktree` text NOT NULL,
  `vcs` text,
  `name` text,
  `icon_url` text,
  `icon_url_override` text,
  `icon_color` text,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `time_initialized` integer,
  `time_active` integer DEFAULT 0 NOT NULL,
  `time_archived` integer,
  `sandboxes` text NOT NULL,
  `commands` text
)""",
    """CREATE TABLE `session_message` (
  `id` text PRIMARY KEY,
  `session_id` text NOT NULL,
  `type` text NOT NULL,
  `seq` integer NOT NULL,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `data` text NOT NULL,
  CONSTRAINT `fk_session_message_session_id_session_v2_id_fk` FOREIGN KEY (`session_id`) REFERENCES `session_v2`(`id`) ON DELETE CASCADE
)""",
    """CREATE TABLE `session_part` (
  `message_id` text NOT NULL,
  `session_id` text NOT NULL,
  `ordinal` integer NOT NULL,
  `type` text NOT NULL,
  `call_id` text,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `data` text NOT NULL,
  CONSTRAINT `session_part_pk` PRIMARY KEY(`message_id`, `ordinal`),
  CONSTRAINT `fk_session_part_message_id_session_message_id_fk` FOREIGN KEY (`message_id`) REFERENCES `session_message`(`id`) ON DELETE CASCADE,
  CONSTRAINT `fk_session_part_session_id_session_v2_id_fk` FOREIGN KEY (`session_id`) REFERENCES `session_v2`(`id`) ON DELETE CASCADE
)""",
    """CREATE TABLE `session_v2` (
  `id` text PRIMARY KEY,
  `project_id` text NOT NULL,
  `workspace_id` text,
  `parent_id` text,
  `fork_session_id` text,
  `fork_boundary` text,
  `slug` text NOT NULL,
  `directory` text NOT NULL,
  `path` text,
  `title` text,
  `version` text NOT NULL,
  `share_url` text,
  `summary_additions` integer,
  `summary_deletions` integer,
  `summary_files` integer,
  `summary_diffs` text,
  `metadata` text,
  `cost` real DEFAULT 0 NOT NULL,
  `tokens_input` integer DEFAULT 0 NOT NULL,
  `tokens_output` integer DEFAULT 0 NOT NULL,
  `tokens_reasoning` integer DEFAULT 0 NOT NULL,
  `tokens_cache_read` integer DEFAULT 0 NOT NULL,
  `tokens_cache_write` integer DEFAULT 0 NOT NULL,
  `revert` text,
  `permission` text,
  `agent` text,
  `model` text,
  `time_created` integer NOT NULL,
  `time_updated` integer NOT NULL,
  `time_busy` integer,
  `time_idle` integer,
  `time_viewed` integer,
  `idle_outcome` text,
  `time_compacting` integer,
  `time_archived` integer,
  `time_suspended` integer,
  `resume_attempts` integer DEFAULT 0 NOT NULL,
  `doorbell` integer DEFAULT false NOT NULL,
  CONSTRAINT `fk_session_v2_project_id_project_id_fk` FOREIGN KEY (`project_id`) REFERENCES `project`(`id`) ON DELETE CASCADE
)""",
    "CREATE UNIQUE INDEX `session_message_session_seq_idx` ON `session_message` (`session_id`,`seq`)",
    "CREATE INDEX `session_message_session_type_seq_idx` ON `session_message` (`session_id`,`type`,`seq`)",
    "CREATE INDEX `session_message_session_time_created_id_idx` ON `session_message` (`session_id`,`time_created`,`id`)",
    "CREATE INDEX `session_message_time_created_idx` ON `session_message` (`time_created`)",
    "CREATE INDEX `session_part_session_message_idx` ON `session_part` (`session_id`,`message_id`,`ordinal`)",
    "CREATE INDEX `session_v2_project_idx` ON `session_v2` (`project_id`)",
    "CREATE INDEX `session_v2_workspace_idx` ON `session_v2` (`workspace_id`)",
    "CREATE INDEX `session_v2_parent_time_updated_idx` ON `session_v2` (`parent_id`,`time_updated`)",
    "CREATE INDEX `session_v2_time_suspended_idx` ON `session_v2` (`time_suspended`) WHERE \"session_v2\".\"time_suspended\" is not null",
    "CREATE INDEX `session_v2_doorbell_idx` ON `session_v2` (`id`) WHERE \"session_v2\".\"doorbell\" = 1",
]


def opencode_tool_part(tl: Tool, cid: str, ts: int, rng) -> dict:
    if tl.op == "read":
        name, inp = "read", {"filePath": tl.path}
    elif tl.op == "edit":
        name, inp = "edit", {"filePath": tl.path, "oldString": tl.old, "newString": tl.new}
    elif tl.op == "write":
        name, inp = "write", {"filePath": tl.path, "content": tl.content}
    elif tl.op == "grep":
        name, inp = "grep", {"pattern": tl.pattern, "path": tl.path}
    elif tl.op == "glob":
        name, inp = "glob", {"pattern": tl.pattern}
    elif tl.op == "task":
        name, inp = "task", {"description": tl.desc, "prompt": tl.content, "subagent_type": "general"}
    else:
        name, inp = "bash", {"command": tl.cmd, "description": tl.desc}
    if tl.result is None:
        if rng.random() < 0.5:
            state = {"status": "streaming", "input": DUMPS(inp)[: rng.randrange(5, 30)]}
        else:
            state = {"status": "running", "input": inp, "metadata": {}}
        timep = {"created": ts}
    elif tl.is_error:
        state = {"status": "error", "input": inp, "error": {"type": "ToolError", "message": (tl.result or "").split("\n")[0][:200]},
                 "content": [{"type": "text", "text": tl.result}]}
        timep = {"created": ts, "ran": ts + 50, "completed": ts + 700}
    else:
        state = {"status": "completed", "input": inp, "content": [{"type": "text", "text": tl.result or "(no output)"}]}
        if rng.random() < 0.5:
            state["metadata"] = {"truncated": False}
        timep = {"created": ts, "ran": ts + 50, "completed": ts + 700}
    if tl.op == "task" and tl.sub is not None and tl.result is not None:
        state.setdefault("metadata", {})["sessionId"] = tl.sub.id
    return {"type": "tool", "id": cid, "name": name, "state": state, "time": timep}


class OpenCodeRows:
    def __init__(self):
        self.sessions, self.messages, self.parts = [], [], []


def opencode_v1_tool_part(tl: Tool, cid: str, ts: int, rng) -> dict:
    """A v1 `part.data` tool part: {type, tool, callID, state}. A failed shell command is
    status `completed` with a nonzero `metadata.exit`, as OpenCode 1.19.6 stores it."""
    v2 = opencode_tool_part(tl, cid, ts, rng)
    name, inp = v2["name"], v2["state"]["input"]
    if tl.result is None:
        state = {"status": "running", "input": inp, "title": tl.desc or name, "metadata": {}, "time": {"start": ts}}
    elif name == "bash":
        out = tl.result or ""
        state = {"status": "completed", "input": inp, "output": out, "title": tl.cmd,
                 "metadata": {"output": out, "exit": tl.exit if tl.is_error else 0, "truncated": False},
                 "time": {"start": ts + 50, "end": ts + 700}}
    elif tl.is_error:
        state = {"status": "error", "input": inp, "error": tl.result or "Error", "time": {"start": ts + 50, "end": ts + 700}}
    else:
        out = tl.result or "(no output)"
        meta = {"preview": out[:200], "truncated": False} if name == "read" else {"truncated": False}
        if tl.op == "task" and tl.sub is not None:
            meta["sessionId"] = tl.sub.id
        state = {"status": "completed", "input": inp, "output": out, "title": tl.path or tl.desc or name, "metadata": meta,
                 "time": {"start": ts + 50, "end": ts + 700}}
    return {"type": "tool", "tool": name, "callID": cid, "state": state}


def opencode_v1_rows(s: Session, rng, project_ids, rows: OpenCodeRows, parent: str = "") -> None:
    """Rows of the release layout: one `message` per user prompt and per assistant step, its
    content in `part` rows (step-start, reasoning, text, tool, step-finish), ordered by ID."""
    f, p = s.flags, s.project
    provider, model = f["provider"]
    tok = {"in": 0, "out": 0, "cr": 0}

    def message(ts, data, updated):
        mid = opencode_id("msg", ts, rng, False)
        rows.messages.append((mid, s.id, ts, updated, DUMPS(data)))
        return mid

    def part(mid, ts, data, updated=None):
        rows.parts.append((opencode_id("prt", ts, rng, False), mid, s.id, ts, updated or ts + 2, DUMPS(data)))

    interrupted = False
    for ti, turn in enumerate(s.turns):
        user = message(turn.ts, {"role": "user", "time": {"created": turn.ts}, "agent": "build",
                                 "model": {"providerID": provider, "modelID": model}, "summary": {"diffs": []}}, turn.ts + 1500)
        part(user, turn.ts + 10, {"type": "text", "text": turn.prompt})
        # Text OpenCode adds itself (file contents for an @-mention, tool notes): never a prompt.
        note = s.decoys.get("synthetic_part") if ti == 0 else (TEXT.words(rng, 4) if not s.golden and rng.random() < 0.03 else None)
        if note:
            part(user, turn.ts + 11, {"type": "text", "text": f"Called the Read tool with the following input: {note}", "synthetic": True})
        for st in turn.steps:
            ts = st.ts
            tl = st.tool
            done = ts + 1500
            inp, outp = rng.randrange(2000, 90000), rng.randrange(20, 1500)
            tok["in"] += inp; tok["out"] += outp; tok["cr"] += inp // 2
            tokens = {"total": inp + outp, "input": inp, "output": outp, "reasoning": 0, "cache": {"read": inp // 2, "write": 0}}
            cost = round(inp * 3e-6 + outp * 1.5e-5, 6)
            stopped = tl is not None and tl.result is None
            data = {"parentID": user, "role": "assistant", "mode": "build", "agent": "build", "path": {"cwd": p.cwd, "root": p.cwd},
                    "cost": cost, "tokens": tokens, "modelID": model, "providerID": provider,
                    "time": {"created": ts} if stopped else {"created": ts, "completed": done}}
            if not stopped:
                data["finish"] = "tool-calls" if tl is not None else "stop"
            mid = message(ts, data, done)
            part(mid, ts, {"type": "step-start"})
            if st.thinking:
                part(mid, ts + 1, {"type": "reasoning", "text": st.thinking, "time": {"start": ts + 1, "end": ts + 400}}, ts + 400)
            if st.reply:
                part(mid, ts + 400, {"type": "text", "text": st.reply, "time": {"start": ts + 400, "end": ts + 480}}, ts + 480)
            if tl is not None:
                cid = ("toolu_01" if provider == "anthropic" else "call_") + rid(rng, 22)
                part(mid, ts + 500, opencode_v1_tool_part(tl, cid, ts + 500, rng), ts + 1200)
                if tl.sub is not None:
                    opencode_v1_rows(tl.sub, rng, project_ids, rows, parent=s.id)
            if stopped:
                interrupted = True
                break
            part(mid, ts + 1400, {"reason": data["finish"], "type": "step-finish", "tokens": tokens, "cost": cost})
        if interrupted:
            break
        if ti == 0 and s.decoys.get("compaction_summary") and len(s.turns) > 1:
            # A compaction between turns: a user message holding only a compaction part, then the
            # summary the model wrote (`summary: true`). Neither is a prompt or a reply.
            ct = turn.end_ts() + 1000
            cu = message(ct, {"role": "user", "time": {"created": ct}, "agent": "build", "model": {"providerID": provider, "modelID": model}}, ct)
            part(cu, ct + 1, {"type": "compaction", "auto": True})
            ca = message(ct + 100, {"parentID": cu, "role": "assistant", "mode": "compaction", "agent": "compaction", "summary": True,
                                    "path": {"cwd": p.cwd, "root": p.cwd}, "cost": 0, "tokens": {"input": 0, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                                    "modelID": model, "providerID": provider, "time": {"created": ct + 100, "completed": ct + 900}, "finish": "stop"}, ct + 900)
            part(ca, ct + 200, {"type": "text", "text": f"Summary so far: the reconciler work continues; {s.decoys['compaction_summary']}."}, ct + 900)
    for sub in s.subagents:
        opencode_v1_rows(sub, rng, project_ids, rows, parent=s.id)
    slug = f"{rng.choice(['brave', 'quiet', 'swift', 'lucky', 'calm', 'eager'])}-{rng.choice(['otter', 'comet', 'falcon', 'cedar', 'harbor', 'maple'])}"
    rows.sessions.append((s.id, project_ids[p.name], parent or None, slug, p.cwd, s.title or f"Subagent: {TEXT.words(rng, 3)}",
                          "1.19.6", round(tok["in"] * 3e-6 + tok["out"] * 1.5e-5, 4), tok["in"], tok["out"], 0, tok["cr"], 0,
                          "build", DUMPS({"id": model, "providerID": provider}), s.start, s.end()))


def opencode_rows(s: Session, rng, project_ids, rows: OpenCodeRows, parent: str = "") -> None:
    f, p = s.flags, s.project
    provider, model = f["provider"]
    seq = [0]
    tok = {"in": 0, "out": 0, "reason": 0, "cr": 0}

    def msg(typ, ts, data, updated=None):
        seq[0] += 1
        mid = opencode_id("msg", ts, rng, False)
        rows.messages.append((mid, s.id, typ, seq[0], ts, updated or ts, DUMPS(data)))
        return mid

    outcome = "succeeded"
    for ti, turn in enumerate(s.turns):
        if not s.golden and rng.random() < 0.02:
            msg("system", turn.ts - 2, {"text": f"Instructions changed: {TEXT.words(rng, 3)} rules loaded.", "description": "Instructions updated", "time": {"created": turn.ts - 2}})
        if not s.golden and rng.random() < 0.02:
            msg("model-switched", turn.ts - 1, {"model": {"id": model, "providerID": provider}, "time": {"created": turn.ts - 1}})
        msg("user", turn.ts, {"text": turn.prompt, "time": {"created": turn.ts}})
        if not s.golden and rng.random() < 0.02:
            msg("synthetic", turn.ts + 1, {"text": f"Called the read tool: {TEXT.words(rng, 3)}", "time": {"created": turn.ts + 1}})
        if not s.golden and rng.random() < 0.01:
            msg("shell", turn.ts + 2, {"shellID": "shl_" + rid(rng, 20), "command": "git status --short", "status": "completed", "exit": 0,
                                        "output": " M " + p.file(rng, absolute=False), "time": {"created": turn.ts + 2, "completed": turn.ts + 90}})
        outcome = "succeeded"
        for si, st in enumerate(turn.steps):
            parts, ts = [], st.ts
            if st.thinking:
                parts.append(("reasoning", None, ts, {"type": "reasoning", "text": st.thinking, "time": {"created": ts, "completed": ts + 400}}))
            if st.reply:
                parts.append(("text", None, ts + 400, {"type": "text", "text": st.reply}))
            tl = st.tool
            if tl is not None:
                cid = ("toolu_01" if provider == "anthropic" else "call_") + rid(rng, 22)
                parts.append(("tool", cid, ts + 500, opencode_tool_part(tl, cid, ts + 500, rng)))
                if tl.result is None:
                    outcome = "interrupted"
            done = ts + 1500
            inp, outp = rng.randrange(2000, 90000), rng.randrange(20, 1500)
            tok["in"] += inp; tok["out"] += outp; tok["cr"] += inp // 2
            data = {"agent": "build", "model": {"id": model, "providerID": provider}, "content": []}
            if outcome != "interrupted":
                data["finish"] = "tool-calls" if tl is not None else "stop"
            data["cost"] = round(inp * 3e-6 + outp * 1.5e-5, 6)
            data["tokens"] = {"input": inp, "output": outp, "reasoning": 0, "cache": {"read": inp // 2, "write": 0}}
            data["time"] = {"created": ts, "completed": done} if outcome != "interrupted" else {"created": ts}
            if f["inline"]:
                data["content"] = [pd for (_, _, _, pd) in parts]
                msg("assistant", ts, data, done)
            else:
                mid = msg("assistant", ts, data, done)
                for o, (ptype, cid, pts, pd) in enumerate(parts):
                    rows.parts.append((mid, s.id, o, ptype, cid, pts, pts + 400, DUMPS(pd)))
            if tl is not None and tl.sub is not None:
                opencode_rows(tl.sub, rng, project_ids, rows, parent=s.id)
        if outcome == "interrupted":
            break
        msg("idle", turn.end_ts(), {"outcome": "succeeded", "time": {"created": turn.end_ts()}})
    for sub in s.subagents:
        opencode_rows(sub, rng, project_ids, rows, parent=s.id)
    slug = f"{rng.choice(['brave', 'quiet', 'swift', 'lucky', 'calm', 'eager'])}-{rng.choice(['otter', 'comet', 'falcon', 'cedar', 'harbor', 'maple'])}"
    end = s.end()
    rows.sessions.append((s.id, project_ids[p.name], parent or None, slug, p.cwd, s.title or f"Subagent: {TEXT.words(rng, 3)}",
                          "2.0.4", round(tok["in"] * 3e-6 + tok["out"] * 1.5e-5, 4), tok["in"], tok["out"], 0, tok["cr"], 0,
                          "build", DUMPS({"id": model, "providerID": provider}), s.start, end, end, outcome if outcome == "interrupted" else "succeeded"))


def write_opencode(home: str, sessions, rng, stats) -> None:
    """opencode.db (release, v1 tables) for most sessions; opencode-next.db (v2 pre-release) for
    the sessions flagged v2. Both in WAL mode with the newest sessions in uncheckpointed frames."""
    d = os.path.join(home, ".local", "share", "opencode")
    os.makedirs(d, exist_ok=True)
    v1 = [s for s in sessions if not s.flags["v2"]]
    v2 = [s for s in sessions if s.flags["v2"]]
    write_opencode_db(os.path.join(d, "opencode.db"), v1, rng, stats, True)
    if v2:
        write_opencode_db(os.path.join(d, "opencode-next.db"), v2, rng, stats, False)


def write_opencode_db(final: str, sessions, rng, stats, release: bool) -> None:
    build = os.path.join(os.path.dirname(final), ".build-" + os.path.basename(final))
    for x in (final, build):
        for suf in ("", "-wal", "-shm"):
            if os.path.exists(x + suf):
                os.remove(x + suf)
    conn = sqlite3.connect(build, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("BEGIN")
    for ddl in OPENCODE_V1_DDL if release else OPENCODE_DDL:
        conn.execute(ddl)
    project_ids = {}
    for name in sorted({s.project.name for s in sessions}):
        pid = f"{random.Random('prj:' + name).getrandbits(160):040x}"
        project_ids[name] = pid
        if release:
            conn.execute("INSERT INTO project(id, worktree, vcs, name, time_created, time_updated, sandboxes) VALUES (?,?,?,?,?,?,?)",
                         (pid, f"{USER_HOME}/code/{name}", "git", name, 1767225600000, 1767225600000, "[]"))
        else:
            conn.execute("INSERT INTO project(id, worktree, vcs, name, time_created, time_updated, time_active, sandboxes) VALUES (?,?,?,?,?,?,?,?)",
                         (pid, f"{USER_HOME}/code/{name}", "git", name, 1767225600000, 1767225600000, 1767225600000, "[]"))
    conn.execute("COMMIT")
    # Golden sessions and the newest ~5% stay in uncheckpointed WAL frames, like a live store.
    ordered = sorted(sessions, key=lambda s: (s.golden is not None, s.start))
    tail = max(1, len(ordered) // 20)
    head_part, tail_part = ordered[:-tail], ordered[-tail:]
    if release:
        sess_sql = ("INSERT INTO session(id, project_id, parent_id, slug, directory, title, version, cost, tokens_input, tokens_output, "
                    "tokens_reasoning, tokens_cache_read, tokens_cache_write, agent, model, time_created, time_updated) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    else:
        sess_sql = ("INSERT INTO session_v2(id, project_id, parent_id, slug, directory, title, version, cost, tokens_input, tokens_output, "
                    "tokens_reasoning, tokens_cache_read, tokens_cache_write, agent, model, time_created, time_updated, time_idle, idle_outcome) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)")
    for chunk, checkpoint in ((head_part, True), (tail_part, False)):
        rows = OpenCodeRows()
        for s in chunk:
            (opencode_v1_rows if release else opencode_rows)(s, rng, project_ids, rows)
        conn.execute("BEGIN")
        conn.executemany(sess_sql, rows.sessions)
        if release:
            conn.executemany("INSERT INTO message VALUES (?,?,?,?,?)", rows.messages)
            conn.executemany("INSERT INTO part VALUES (?,?,?,?,?,?)", rows.parts)
        else:
            conn.executemany("INSERT INTO session_message VALUES (?,?,?,?,?,?,?)", rows.messages)
            conn.executemany("INSERT INTO session_part VALUES (?,?,?,?,?,?,?,?)", rows.parts)
        conn.execute("COMMIT")
        stats.rows += len(rows.messages) + len(rows.parts)
        if checkpoint:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("PRAGMA wal_autocheckpoint=0")
    # Copy db + wal + shm while the writer is still open, so the WAL frames survive.
    for suf in ("", "-wal", "-shm"):
        shutil.copyfile(build + suf, final + suf)
    conn.close()
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(build + suf):
            os.remove(build + suf)
    for suf in ("", "-wal", "-shm"):
        stats.file(final + suf)


# ---------------------------------------------------------------------------
# Antigravity: ~/.gemini/antigravity/{brain/<id>/..., conversation_summaries.db, annotations/}
# ---------------------------------------------------------------------------

AG_SUMMARIES_DDL = [
    """CREATE TABLE `conversation_summaries` (
  `conversation_id` text PRIMARY KEY,
  `title` text NOT NULL DEFAULT "",
  `preview` text NOT NULL DEFAULT "",
  `step_count` integer NOT NULL DEFAULT 0,
  `last_modified_time` datetime NOT NULL,
  `workspace_uris` text NOT NULL,
  `status` text NOT NULL DEFAULT "",
  `source` text NOT NULL DEFAULT "",
  `project_id` text NOT NULL DEFAULT "",
  `agent_name` text NOT NULL DEFAULT "",
  `parent_conversation_id` text NOT NULL DEFAULT "",
  `nesting_depth` integer NOT NULL DEFAULT 0,
  `battle_id` text NOT NULL DEFAULT "",
  `winning_conversation_id` text NOT NULL DEFAULT "",
  `not_fully_idle` numeric NOT NULL DEFAULT false,
  `killed` numeric NOT NULL DEFAULT false,
  `last_user_input_time` datetime NOT NULL,
  `last_user_input_step_index` integer NOT NULL DEFAULT -1,
  `app_data_dir` text NOT NULL DEFAULT "",
  `raw_summary` blob,
  `group_id` text NOT NULL DEFAULT ""
)""",
    "CREATE TABLE `conversation_parents` (`conversation_id` text PRIMARY KEY, `parent_id` text NOT NULL) WITHOUT ROWID",
    "CREATE TABLE `search_schema_version` (`version` integer NOT NULL)",
    "INSERT INTO search_schema_version(version) VALUES (3)",
]
AG_FTS_DDL = """CREATE VIRTUAL TABLE conversations_fts USING fts5(
  conversation_id UNINDEXED, chunk_index UNINDEXED,
  chunk_first_step UNINDEXED, chunk_last_step UNINDEXED,
  last_modified_time UNINDEXED, step_count UNINDEXED,
  last_step_created_at UNINDEXED, archived UNINDEXED,
  user_step_byte_offsets UNINDEXED, agent_step_byte_offsets UNINDEXED,
  title, workspace, project, user_body, agent_body,
  tokenize = 'unicode61 remove_diacritics 2', prefix = '1 2 3'
)"""
AG_CHUNK = 102_400
AG_FIELD_CAP = 4096
SENTINEL = "0001-01-01 00:00:00+00:00"


def q(v) -> str:
    """Antigravity tool args: every value is a JSON-encoded string."""
    return DUMPS(v)


def ag_tool(tl: Tool, p: Project):
    if tl.op == "read":
        return "read_file", {"Path": q(tl.path), "toolSummary": q(f"Read {tl.path.rsplit('/', 1)[-1]}")}
    if tl.op == "edit":
        return "edit_file", {"Path": q(tl.path), "Instruction": q("Apply the change"), "TargetContent": q(tl.old),
                             "ReplacementContent": q(tl.new), "toolSummary": q(f"Edit {tl.path.rsplit('/', 1)[-1]}")}
    if tl.op == "write":
        return "write_file", {"Path": q(tl.path), "Content": q(tl.content), "Overwrite": "false", "toolSummary": q("Create file")}
    if tl.op == "task":
        return "invoke_subagent", {"TypeName": q("research"), "Prompt": q(tl.content), "toolSummary": q(tl.desc)}
    if tl.op == "grep":
        cmd = f"rg -n \"{tl.pattern}\" {tl.path}"
    elif tl.op == "glob":
        cmd = f"rg --files -g '{tl.pattern}'"
    else:
        cmd = tl.cmd
    return "run_command", {"CommandLine": q(cmd), "Cwd": q(p.cwd), "WaitMsBeforeAsync": "5000", "toolSummary": q(tl.desc or "Run command")}


def ag_lines(s: Session, rng, delegated_by: str = ""):
    """(list of step dicts, step_count, last user step index, last user ts)."""
    f, p = s.flags, s.project
    steps = []
    idx = [0]

    def add(d):
        if rng.random() < 0.04 and not s.golden:
            idx[0] += 1  # internal step not rendered in the JSONL
        rec = {"step_index": idx[0]}
        rec.update(d)
        steps.append(rec)
        idx[0] += 1

    t0 = s.turns[0].ts if s.turns else s.start
    if f.get("sdk_hook"):
        hook = "The following system message was injected by a SessionStart hook: " + (s.decoys.get("sdk_hook") or TEXT.words(rng, 8))
        add({"source": "SYSTEM_SDK", "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": iso_s(t0 - 2000),
             "content": f"<SYSTEM_MESSAGE>\n{hook}\n</SYSTEM_MESSAGE>"})
    last_user_idx, last_user_ts = -1, None
    for ti, turn in enumerate(s.turns):
        if delegated_by and ti == 0:
            add({"source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": iso_s(turn.ts),
                 "content": f"<SYSTEM_MESSAGE>\n[Message] timestamp={iso_s(turn.ts)} sender={delegated_by} priority=normal content={turn.prompt}\n</SYSTEM_MESSAGE>"})
        else:
            meta = f"The current local time is: {iso_s(turn.ts)}."
            if s.decoys.get("additional_metadata") and ti == 0:
                meta += f" Active document: {s.decoys['additional_metadata']}.md"
            last_user_idx, last_user_ts = idx[0], turn.ts
            add({"source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE", "created_at": iso_s(turn.ts),
                 "content": f"<USER_REQUEST>\n{turn.prompt}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n{meta}\n</ADDITIONAL_METADATA>"})
        if s.decoys.get("system_message") and ti == 1:
            add({"source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": iso_s(turn.ts + 1000),
                 "content": f"<SYSTEM_MESSAGE>\n[Message] timestamp={iso_s(turn.ts)} sender={s.id}/task-3 priority=low content=Background task finished: {s.decoys['system_message']}\n</SYSTEM_MESSAGE>"})
        elif not s.golden and rng.random() < 0.03:
            add({"source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE", "created_at": iso_s(turn.ts + 1000),
                 "content": f"<SYSTEM_MESSAGE>\n[Message] timestamp={iso_s(turn.ts)} sender={s.id}/task-{rng.randrange(1, 9)} priority=low content=Command completed with exit code 0\n</SYSTEM_MESSAGE>"})
        for st in turn.steps:
            d = {"source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE", "created_at": iso_s(st.ts)}
            if st.reply:
                d["content"] = st.reply
            if st.thinking:
                d["thinking"] = st.thinking
            tl = st.tool
            if tl is not None:
                name, args = ag_tool(tl, p)
                d["tool_calls"] = [{"name": name, "args": args}]
            d.update(model=f["model"], input_tokens=rng.randrange(4000, 120000), cache_read_tokens=rng.randrange(0, 100000),
                     output_tokens=rng.randrange(10, 2000))
            add(d)
            if tl is not None and tl.result is not None and f.get("v16") and name == "run_command":
                add({"source": "MODEL", "type": "GENERIC", "status": "DONE", "exit_code": (tl.exit or 1) if tl.is_error else 0,
                     "created_at": iso_s(st.ts + 1000), "content": tl.result})
            elif tl is not None and tl.result is not None:
                content = tl.result
                if tl.op == "task" and tl.sub is not None:
                    # agy 1.6: the spawn returns at once, naming the new conversation.
                    content = (f"Created At: {iso_s(st.ts)}\nCompleted At: {iso_s(st.ts)}\nCreated the following subagent:\n"
                               + json.dumps({"conversationId": tl.sub.id, "workspaceUris": [f"file://{p.cwd}"]}, indent=2))
                g = {"source": "MODEL", "type": "GENERIC", "status": "ERROR" if tl.is_error else "DONE", "created_at": iso_s(st.ts + 1000),
                     "content": content}
                if tl.is_error:
                    g["error"] = f"command exited with code {tl.exit}" if tl.op == "bash" else "file not found"
                elif f.get("linux"):
                    g["error"] = ""
                add(g)
        if not s.golden and rng.random() < 0.02:
            add({"source": "SYSTEM", "type": "CHECKPOINT", "status": "DONE", "created_at": iso_s(turn.end_ts())})
    return steps, idx[0], last_user_idx, last_user_ts


def ag_compact(rec: dict) -> dict:
    out, cut = dict(rec), []
    for k in ("content", "thinking"):
        v = out.get(k)
        if isinstance(v, str) and len(v) > AG_FIELD_CAP:
            out[k] = v[:AG_FIELD_CAP] + "…[truncated]"
            cut.append(k)
    if "tool_calls" in out and len(DUMPS(out["tool_calls"])) > AG_FIELD_CAP:
        out["tool_calls"] = [{"name": c["name"], "args": {k: (v[:1024] + "…" if len(v) > 1024 else v) for k, v in c["args"].items()}} for c in out["tool_calls"]]
        cut.append("tool_calls")
    if cut:
        out["truncated_fields"] = cut
    return out


class AgRoot:
    def __init__(self, path, app_dir):
        self.path, self.app_dir, self.rows, self.fts = path, app_dir, [], []


def ag_write_conversation(root: AgRoot, s: Session, rng, stats, delegated_by="", parent="", decoy=False):
    steps, step_count, lu_idx, lu_ts = ag_lines(s, rng, delegated_by)
    brain = os.path.join(root.path, "brain", s.id)
    logs = os.path.join(brain, ".system_generated", "logs")
    os.makedirs(logs, exist_ok=True)
    full = "".join(jl(r) for r in steps).encode("utf-8")
    compact = "".join(jl(ag_compact(r)) for r in steps).encode("utf-8")
    end = s.end()
    for name, data in (("transcript_full", full), ("transcript", compact)):
        path = os.path.join(logs, f"{name}.jsonl")
        with open(path, "wb") as fh:
            fh.write(data)
        set_mtime(path, end)
        stats.file(path, decoy=decoy or name == "transcript")
        cdir = os.path.join(logs, "chunks", name)
        os.makedirs(cdir, exist_ok=True)
        for i in range(0, max(len(data), 1), AG_CHUNK):
            cp = os.path.join(cdir, f"{i // AG_CHUNK:08d}.jsonl")
            with open(cp, "wb") as fh:
                fh.write(data[i:i + AG_CHUNK])
            stats.file(cp, decoy=True)
    title = s.title
    if not parent:
        with open(os.path.join(root.path, "annotations", f"{s.id}.pbtxt"), "w") as fh:
            fh.write(f'title: "{title}"\nlast_user_view_time: {{\n  seconds: {end // 1000}\n}}\n')
    if s.flags.get("artifacts") and not parent:
        done = rng.randrange(0, 5)
        items = [f"- [{'x' if i < done else ' '}] {rng.choice(VERBS).capitalize()} {s.project.ident(rng)}" for i in range(rng.randrange(2, 7))]
        arts = {"task.md": f"# {title}\n\n" + "\n".join(items) + "\n"}
        if rng.random() < 0.5 or s.golden:
            arts["implementation_plan.md"] = f"# Implementation plan\n\n## Proposed changes\n\n{TEXT.reply(rng, s.project, True)}\n"
        for name, body in arts.items():
            ap = os.path.join(brain, name)
            with open(ap, "w") as fh:
                fh.write(body)
            with open(ap + ".metadata.json", "w") as fh:
                fh.write(DUMPS({"summary": title, "updatedAt": iso_ms(end), "requestFeedback": False, "userFacing": True}))
    root.rows.append((s.id, "" if parent else title, "" if parent else (s.turns[0].prompt[:200] if s.turns else ""), step_count,
                      sqlite_time(end), DUMPS([f"file://{s.project.cwd}"]), "CASCADE_RUN_STATUS_IDLE",
                      "CORTEX_TRAJECTORY_SOURCE_CLI" if root.app_dir == "antigravity-cli" else "", "",
                      "research" if parent else "", parent, 1 if parent else 0,
                      SENTINEL if parent or lu_ts is None else sqlite_time(lu_ts), -1 if parent else lu_idx, root.app_dir))
    if not parent:
        root.fts.append((s.id, -1, None, None, sqlite_time(end), step_count, end * 1_000_000, 0, None, None, title, s.project.cwd, s.project.name, "", ""))
        root.fts.append((s.id, 0, 0, step_count - 1, None, None, None, None, "[]", "[]", "", "", "",
                         "\n".join(t.prompt for t in s.turns)[:20000], "\n".join(st.reply for t in s.turns for st in t.steps if st.reply)[:20000]))
    subs = [st.tool.sub for t in s.turns for st in t.steps if st.tool is not None and st.tool.sub is not None] + s.subagents
    for sub in subs:
        sdir = os.path.join(brain, ".system_generated", "subagents")
        os.makedirs(sdir, exist_ok=True)
        with open(os.path.join(sdir, f"{sub.id}.json"), "w") as fh:
            fh.write(json.dumps({"conversationId": sub.id, "subagentDescriptor": {"typeName": "research", "role": "Code explorer"},
                                 "state": "SUBAGENT_STATE_ALIVE", "spawnStepIndex": 3, "workspaceUris": [f"file://{s.project.cwd}"]}, indent=2))
        ag_write_conversation(root, sub, rng, stats, delegated_by=s.id, parent=s.id, decoy=True)


def ag_write_db(root: AgRoot, stats, extra_rows=()):
    path = os.path.join(root.path, "conversation_summaries.db")
    for suf in ("", "-wal", "-shm"):
        if os.path.exists(path + suf):
            os.remove(path + suf)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("BEGIN")
    for ddl in AG_SUMMARIES_DDL:
        conn.execute(ddl)
    try:
        conn.execute(AG_FTS_DDL)
        has_fts = True
    except sqlite3.OperationalError:
        has_fts = False  # Python built without FTS5: the table is optional for readers anyway
    cols = ("conversation_id,title,preview,step_count,last_modified_time,workspace_uris,status,source,project_id,agent_name,"
            "parent_conversation_id,nesting_depth,last_user_input_time,last_user_input_step_index,app_data_dir")
    conn.executemany(f"INSERT INTO conversation_summaries({cols}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", list(root.rows) + list(extra_rows))
    if has_fts:
        conn.executemany("INSERT INTO conversations_fts VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", root.fts)
    conn.execute("COMMIT")
    conn.close()
    stats.file(path)


def write_antigravity(home: str, sessions, rng, stats) -> None:
    g = os.path.join(home, ".gemini")
    app = AgRoot(os.path.join(g, "antigravity"), "antigravity")
    cli = AgRoot(os.path.join(g, "antigravity-cli"), "antigravity-cli")
    for r in (app, cli):
        os.makedirs(os.path.join(r.path, "annotations"), exist_ok=True)
        os.makedirs(os.path.join(r.path, "brain"), exist_ok=True)
    history = []
    for s in sessions:
        root = cli if s.flags.get("cli") else app
        ag_write_conversation(root, s, rng, stats)
        if root is cli:
            for i, t in enumerate(s.turns):
                rec = {"display": t.prompt.split("\n")[0], "timestamp": t.ts, "workspace": s.project.cwd, "type": "prompt"}
                if i:
                    rec["conversationId"] = s.id
                history.append((t.ts, rec))
    # A zero-step conversation: summary row only, sentinel times, no brain directory.
    zero = uuid4(rng)
    app.rows.append((zero, "", "", 0, SENTINEL, "[]", "CASCADE_RUN_STATUS_IDLE", "", "", "", "", 0, SENTINEL, -1, "antigravity"))
    # The app mirrors CLI rows into its own index with source=CLI; the brain stays under antigravity-cli.
    mirrored = [(r[0], r[1], r[2], r[3], r[4], r[5], r[6], "CORTEX_TRAJECTORY_SOURCE_CLI", r[8], r[9], r[10], r[11], r[12], r[13], "antigravity")
                for r in cli.rows if r[11] == 0]
    ag_write_db(app, stats, mirrored)
    if cli.rows:
        ag_write_db(cli, stats)
        hp = os.path.join(cli.path, "history.jsonl")
        with open(hp, "w") as fh:
            fh.writelines(jl(r) for _, r in sorted(history, key=lambda x: x[0]))
    # Decoy: the 2.0 install wizard's backup copy (byte copies plus one backup-only conversation).
    bk = os.path.join(g, "antigravity-backup")
    copies = [s for s in sessions if s.golden == "A"] + [s for s in sessions if not s.flags.get("cli") and not s.golden][:3]
    for s in copies:
        src = os.path.join(app.path, "brain", s.id)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(bk, "brain", s.id), dirs_exist_ok=True)
    golden_a = [s for s in sessions if s.golden == "A"]
    if golden_a:
        broot = AgRoot(bk, "antigravity")
        os.makedirs(os.path.join(bk, "annotations"), exist_ok=True)
        p = golden_a[0].project
        term = GOLDEN_DECOYS["antigravity"]["backup_only_conversation"]
        bs = Session("antigravity", "a9a90bb0-5eed-4a11-8b00-0000000000b0", p, golden_a[0].start - 86400_000, "Old backup conversation",
                     [Turn(golden_a[0].start - 86400_000, f"where is {term} configured?", [Step(golden_a[0].start - 86395_000, reply="In config.go.")])])
        set_flags(random.Random("golden-backup"), bs)
        bs.flags.update(artifacts=False, sdk_hook=False)
        ag_write_conversation(broot, bs, rng, stats, decoy=True)
    for dp, _, fs in os.walk(bk):
        for fn in fs:
            stats.file(os.path.join(dp, fn), decoy=True)


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

class Stats:
    def __init__(self):
        self.files, self.decoy_files, self.bytes, self.decoy_bytes, self.rows = 0, 0, 0, 0, 0
        self.seen = set()

    def file(self, path, decoy=False):
        if path in self.seen or not os.path.exists(path):
            return
        self.seen.add(path)
        size = os.path.getsize(path)
        if decoy:
            self.decoy_files += 1
            self.decoy_bytes += size
        else:
            self.files += 1
            self.bytes += size


WRITERS = {"claude": write_claude, "codex": write_codex, "opencode": write_opencode, "antigravity": write_antigravity}
HARNESS_DIRS = {"claude": [".claude"], "codex": [".codex"], "opencode": [".local/share/opencode"],
                "antigravity": [".gemini/antigravity", ".gemini/antigravity-cli", ".gemini/antigravity-backup"]}


def counts(sessions):
    c = {"sessions": len(sessions), "turns": 0, "events": 0, "by_kind": {k: 0 for k in KINDS}}
    for s in sessions:
        c["turns"] += len(s.turns)
        for t in s.turns:
            for k in t.kinds():
                c["by_kind"][k] += 1
                c["events"] += 1
    return c


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--home", required=True, help="fake HOME to write into (harness directories inside it are replaced)")
    ap.add_argument("--events", type=int, required=True, help="main-agent events to write, split across harnesses")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--harness", default=",".join(HARNESSES), help="comma-separated subset of " + ",".join(HARNESSES))
    ap.add_argument("--golden", action="store_true", help="add the fixed golden sessions and write golden.json")
    ap.add_argument("--end", default=DEFAULT_END, help="newest possible timestamp; history spans the 90 days before it")
    args = ap.parse_args(argv)
    harnesses = [h.strip() for h in args.harness.split(",") if h.strip()]
    for h in harnesses:
        if h not in HARNESSES:
            ap.error(f"unknown harness {h!r}")
    home = os.path.abspath(args.home)
    if os.path.realpath(home) == os.path.realpath(os.path.expanduser("~")):
        ap.error("--home must not be your real home directory")
    end = parse_iso(args.end)
    t_start = time.time()
    for h in harnesses:
        for d in HARNESS_DIRS[h]:
            shutil.rmtree(os.path.join(home, d), ignore_errors=True)
    os.makedirs(home, exist_ok=True)
    projects = [Project(n, random.Random(f"{args.seed}:project:{n}")) for n in DOMAINS]
    base, rem = divmod(args.events, len(harnesses))
    manifest = {"generator": "blood/bench/gen_history.py", "version": 1, "seed": args.seed, "events": args.events,
                "end": args.end, "span_days": SPAN_DAYS, "golden": args.golden, "harnesses": {}}
    golden_by_h, extras = {}, {}
    for i, h in enumerate(harnesses):
        budget = base + (1 if i < rem else 0)
        sessions = []
        if args.golden:
            gs, extras[h] = golden_sessions(h, end)
            golden_by_h[h] = gs
            sessions += gs
            budget = max(0, budget - sum(s.n_events() for s in gs))
        rng = random.Random(f"{args.seed}:{h}")
        sessions += gen_sessions(rng, h, projects, budget, end)
        stats = Stats()
        t0 = time.time()
        WRITERS[h](home, sessions, random.Random(f"{args.seed}:{h}:write"), stats)
        c = counts(sessions)
        c.update(files=stats.files, bytes=stats.bytes, decoy_files=stats.decoy_files, decoy_bytes=stats.decoy_bytes, seconds=round(time.time() - t0, 2))
        if stats.rows:
            c["db_rows"] = stats.rows
        c["subagent_sessions"] = sum(1 for s in sessions for t in s.turns for st in t.steps if st.tool is not None and st.tool.sub is not None) \
            + sum(len(s.subagents) for s in sessions)
        manifest["harnesses"][h] = c
    manifest["seconds"] = round(time.time() - t_start, 2)
    with open(os.path.join(home, "manifest.json"), "w") as fh:
        json.dump(manifest, fh, indent=2)
        fh.write("\n")
    if args.golden:
        g = golden_manifest(golden_by_h, extras, args.end)
        with open(os.path.join(home, "golden.json"), "w") as fh:
            json.dump(g, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    total = sum(c["events"] for c in manifest["harnesses"].values())
    mb = sum(c["bytes"] for c in manifest["harnesses"].values()) / 1e6
    print(f"wrote {total} events ({mb:.1f} MB of sources, decoys excluded) for {','.join(harnesses)} into {home} in {manifest['seconds']}s", file=sys.stderr)
    for h, c in manifest["harnesses"].items():
        print(f"  {h:12} {c['sessions']:5} sessions {c['turns']:6} turns {c['events']:7} events {c['bytes'] / 1e6:7.1f} MB "
              f"(+{c['decoy_bytes'] / 1e6:.1f} MB decoys)  {c['seconds']}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
