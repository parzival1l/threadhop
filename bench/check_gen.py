#!/usr/bin/env python3
"""Validates what gen_history.py wrote, by reading it back with small reference readers.

    python3 blood/bench/check_gen.py --home DIR [--golden-ref blood/bench/golden.json]

Checks, per harness present in <home>/manifest.json:
  - every JSONL line parses; Antigravity chunk files concatenate to their transcript
  - SQLite schemas match the upstream DDL (OpenCode v1.19.6 release tables in opencode.db, the
    v2 tables of dev @ 01ee7cf7 in opencode-next.db, Antigravity conversation_summaries), WAL
    mode, OpenCode WAL frames left uncheckpointed
  - sessions, turns and events by kind, as read back, equal the manifest counts
  - with golden.json: every term sits at exactly its manifest position and nowhere else,
    decoy terms are on disk but never in any event, subagent terms only in their child session
    (which names the golden parent), the golden path is named by
    exactly K tool calls at the listed positions, and the failed-then-passed command flags
    match; optionally golden.json equals the committed reference
Stdlib only; independent of the Blood adapters. Exits 1 on the first failed group.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import sys

KINDS = ("prompt", "thinking", "reply", "tool_call", "tool_result")
FAILS = []


def fail(msg):
    FAILS.append(msg)


def check(cond, msg):
    if not cond:
        fail(msg)


class Ev:
    __slots__ = ("kind", "text", "paths", "is_error")

    def __init__(self, kind, text, paths=(), is_error=False):
        self.kind, self.text, self.paths, self.is_error = kind, text, list(paths), is_error


class Reader:
    """Collects sessions -> turns -> events; events before the first prompt are dropped."""

    def __init__(self):
        self.sessions = {}
        self.children = {}   # subagent sessions, read like the others
        self.parents = {}    # child ID -> parent session ID

    def start(self, sid):
        self.cur = self.sessions.setdefault(sid, [])

    def start_child(self, cid, parent):
        self.cur = self.children.setdefault(cid, [])
        self.parents[cid] = parent

    def add(self, ev: Ev):
        if ev.kind == "prompt":
            self.cur.append([ev])
        elif self.cur:
            self.cur[-1].append(ev)


def jsonl(path):
    with open(path, encoding="utf-8") as fh:
        data = fh.read()
    check(data == "" or data.endswith("\n"), f"{path}: last line has no newline")
    out = []
    for i, line in enumerate(data.split("\n")[:-1], 1):
        try:
            out.append(json.loads(line))
        except ValueError as e:
            fail(f"{path}:{i}: invalid JSON: {e}")
    return out


def words_with_slash(cmd):
    return [w.strip("'\"") for w in re.split(r"[\s;|&<>()`]+", cmd) if "/" in w]


# ---------------------------------------------------------------------------
# Claude Code
# ---------------------------------------------------------------------------

def strip_tag(text, tag):
    return re.sub(rf"<{tag}>.*?</{tag}>", "", text, flags=re.S)


def read_claude(home):
    r = Reader()
    root = os.path.join(home, ".claude", "projects")
    files = [p for p in glob.glob(os.path.join(root, "*", "*.jsonl")) if not os.path.basename(p).startswith("agent-")]
    subs = glob.glob(os.path.join(root, "*", "agent-*.jsonl")) + glob.glob(os.path.join(root, "*", "*", "subagents", "*.jsonl"))
    for p in sorted(files):
        claude_file(r, p, os.path.basename(p)[:-6], False)
    # A subagent file is a child session `<agentId>` of the session its lines name.
    for p in sorted(subs):
        recs = jsonl(p)
        for rec in recs:
            check(rec.get("isSidechain") is True and rec.get("agentId"), f"{p}: subagent line without isSidechain/agentId")
        parent = recs[0].get("sessionId") if recs else ""
        check(parent in r.sessions, f"{p}: subagent of unknown session {parent}")
        r.start_child(os.path.basename(p)[6:-6], parent)
        claude_file(r, p, parent, True, recs)
    return r


def claude_file(r, p, sid, sub, recs=None):
    if not sub:
        r.start(sid)
    seen, last, call_ids = set(), None, set()  # last = (mid, kind) of the previous text event
    for rec in recs if recs is not None else jsonl(p):
        t = rec.get("type")
        # Only user/assistant records carry content; api-request*, cost-state, ai-title and the
        # rest are ignored. Sidechain lines count only in their own subagent file.
        if t not in ("user", "assistant") or rec.get("isMeta") or (not sub and (rec.get("isSidechain") or rec.get("agentId"))):
            continue
        check(rec.get("sessionId") == sid, f"{p}: sessionId {rec.get('sessionId')} != file name")
        u = rec.get("uuid")
        if u in seen:
            continue
        seen.add(u)
        content = rec["message"]["content"]
        if t == "user":
            last = None
            if isinstance(content, list) and any(b.get("type") == "tool_result" for b in content):
                for b in content:
                    if b.get("type") == "tool_result":
                        check(b["tool_use_id"] in call_ids, f"{p}: tool_result for unknown tool_use {b['tool_use_id']}")
                        c = b.get("content")
                        text = c if isinstance(c, str) else "\n".join(x.get("text", "") for x in c)
                        r.add(Ev("tool_result", text, is_error=bool(b.get("is_error"))))
                continue
            # A task notification is written by Claude Code, not typed: never a prompt.
            if rec.get("promptSource") == "system" or (rec.get("origin") or {}).get("kind") == "task-notification":
                check("<task-notification>" in str(content), f"{p}: system-originated user line without a task notification")
                continue
            texts = [content] if isinstance(content, str) else [b.get("text", "") for b in content if b.get("type") == "text"]
            text = strip_tag(strip_tag("\n\n".join(texts), "system-reminder"), "task-notification").strip()
            if text and not text.startswith("[Request interrupted"):
                r.add(Ev("prompt", text))
            continue
        mid = rec["message"].get("id")
        for b in content:
            bt = b.get("type")
            if bt in ("text", "thinking"):
                kind = "reply" if bt == "text" else "thinking"
                text = b.get("text") if bt == "text" else b.get("thinking")
                if last == (mid, kind) and r.cur and r.cur[-1][-1].kind == kind:
                    r.cur[-1][-1].text += "\n\n" + text
                else:
                    r.add(Ev(kind, text))
                last = (mid, kind)
            elif bt == "tool_use":
                call_ids.add(b["id"])
                inp = b["input"]
                paths = [inp[k] for k in ("file_path", "path") if inp.get(k)]
                if b["name"] == "Bash":
                    paths += words_with_slash(inp.get("command", ""))
                r.add(Ev("tool_call", b["name"] + " " + json.dumps(inp, ensure_ascii=False), paths))
                last = (mid, "tool_call")


# ---------------------------------------------------------------------------
# Codex
# ---------------------------------------------------------------------------

INJECTED = ("<environment_context>", "<user_instructions>", "# AGENTS.md instructions", "<permissions instructions>")


def read_codex(home):
    r = Reader()
    for p in sorted(glob.glob(os.path.join(home, ".codex", "sessions", "*", "*", "*", "rollout-*.jsonl"))):
        recs = jsonl(p)
        check(recs and recs[0]["type"] == "session_meta", f"{p}: first line is not session_meta")
        meta = recs[0]["payload"]
        m = re.search(r"rollout-(\d{4})-(\d\d)-(\d\d)T(\d\d)-(\d\d)-(\d\d)-(.+)\.jsonl$", p)
        check(m and m.group(7) == meta["id"], f"{p}: file name does not end with session id")
        check(m and meta["timestamp"].startswith(f"{m.group(1)}-{m.group(2)}-{m.group(3)}T{m.group(4)}:{m.group(5)}:{m.group(6)}"),
              f"{p}: file name time != session_meta.timestamp")
        check(p.split(os.sep)[-4:-1] == [m.group(1), m.group(2), m.group(3)], f"{p}: directory date != file name date")
        if meta.get("parent_thread_id") or isinstance(meta.get("source"), dict):
            r.start_child(meta["id"], meta.get("parent_thread_id") or meta["source"]["subagent"]["thread_spawn"]["parent_thread_id"])
        else:
            r.start(meta["id"])
        prompts, user_events, legacy = 0, 0, meta.get("history_mode") == "legacy"
        ordinals = [x.get("ordinal") for x in recs]
        if not legacy:
            check(ordinals == list(range(len(recs))), f"{p}: paginated ordinals are not 0..n-1")
        calls = set()
        for rec in recs:
            pl = rec["payload"]
            if rec["type"] == "event_msg" and pl["type"] == "user_message":
                user_events += 1
            if rec["type"] != "response_item":
                continue
            t = pl["type"]
            if t == "message":
                text = "\n".join(c.get("text", "") for c in pl["content"])
                if pl["role"] == "user" and not text.startswith(INJECTED):
                    r.add(Ev("prompt", text))
                    prompts += 1
                elif pl["role"] == "assistant":
                    r.add(Ev("reply", text))
            elif t == "reasoning":
                text = "\n".join(s["text"] for s in pl.get("summary") or [])
                if text:
                    r.add(Ev("thinking", text))
            elif t == "function_call":
                args = json.loads(pl["arguments"])
                calls.add(pl["call_id"])
                r.add(Ev("tool_call", pl["name"] + " " + pl["arguments"], words_with_slash(args.get("cmd", ""))))
            elif t == "custom_tool_call":
                calls.add(pl["call_id"])
                paths = re.findall(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", pl["input"], re.M)
                r.add(Ev("tool_call", pl["name"] + " " + pl["input"], paths))
            elif t in ("function_call_output", "custom_tool_call_output"):
                check(pl["call_id"] in calls, f"{p}: output for unknown call {pl['call_id']}")
                out = pl["output"]
                text = out if isinstance(out, str) else "\n".join(c.get("text", "") for c in out)
                # Exec output with its exit header is always a plain string; arrays carry no exit code.
                m2 = re.search(r"^Process exited with code (\d+)$", text, re.M) if isinstance(out, str) else None
                r.add(Ev("tool_result", text, is_error=bool(m2 and m2.group(1) != "0")))
        if legacy:
            check(user_events == prompts, f"{p}: legacy file has {user_events} user_message events for {prompts} prompts")
        else:
            check(user_events == 0, f"{p}: paginated file has user_message events")
    return r


# ---------------------------------------------------------------------------
# OpenCode
# ---------------------------------------------------------------------------

OC_COLUMNS = {
    "session_message": ["id", "session_id", "type", "seq", "time_created", "time_updated", "data"],
    "session_part": ["message_id", "session_id", "ordinal", "type", "call_id", "time_created", "time_updated", "data"],
}
# Columns the research doc names for session_v2 (it lists them with "…"); the table must have all of them.
OC_V2_REQUIRED = ["id", "project_id", "parent_id", "fork_session_id", "slug", "directory", "title", "version", "agent", "model", "cost",
                  "tokens_input", "tokens_output", "tokens_reasoning", "tokens_cache_read", "tokens_cache_write",
                  "time_created", "time_updated", "time_archived"]


def ro(path):
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


# v1 (releases through 1.19.6): packages/core/src/session/sql.ts @ v1.19.6.
OC_V1_COLUMNS = {
    "session": ["id", "project_id", "workspace_id", "parent_id", "slug", "directory", "path", "title", "version", "share_url",
                "summary_additions", "summary_deletions", "summary_files", "summary_diffs", "metadata", "cost", "tokens_input",
                "tokens_output", "tokens_reasoning", "tokens_cache_read", "tokens_cache_write", "revert", "permission", "agent",
                "model", "time_created", "time_updated", "time_compacting", "time_archived"],
    "message": ["id", "session_id", "time_created", "time_updated", "data"],
    "part": ["id", "message_id", "session_id", "time_created", "time_updated", "data"],
    "session_message": ["id", "session_id", "type", "seq", "time_created", "time_updated", "data"],
}


def index_on(conn, table, cols):
    return any([c[2] for c in conn.execute(f"PRAGMA index_info('{ix[1]}')")] == cols for ix in conn.execute(f"PRAGMA index_list({table})"))


def oc_tool(r, name, st, is_error, text):
    inp = st["input"] if isinstance(st["input"], dict) else {}
    paths = [inp[k] for k in ("filePath", "path") if inp.get(k)] + words_with_slash(inp.get("command", ""))
    r.add(Ev("tool_call", name + " " + json.dumps(st["input"], ensure_ascii=False), paths))
    if st["status"] in ("completed", "error"):
        r.add(Ev("tool_result", text, is_error=is_error))


def read_opencode(home):
    r = Reader()
    d = os.path.join(home, ".local", "share", "opencode")
    dbs = sorted(glob.glob(os.path.join(d, "opencode*.db")))
    check(os.path.join(d, "opencode.db") in dbs, "opencode.db is missing")
    for path in dbs:
        conn = ro(path)
        check(conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal", f"{path} is not in WAL mode")
        check(os.path.exists(path + "-wal") and os.path.getsize(path + "-wal") > 0, f"{path}-wal is missing or empty (expected uncheckpointed frames)")
        tables = {t for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "session_v2" in tables:
            read_opencode_v2(conn, r)
        else:
            read_opencode_v1(conn, r, path)
        conn.close()
    return r


def read_opencode_v1(conn, r, path):
    for t, cols in OC_V1_COLUMNS.items():
        check(columns(conn, t) == cols, f"{path}: {t} columns {columns(conn, t)} != {cols}")
    check(conn.execute("SELECT count(*) FROM session_message").fetchone()[0] == 0, f"{path}: session_message is not empty in a release DB")
    check(index_on(conn, "message", ["session_id", "time_created", "id"]), f"{path}: no message (session_id, time_created, id) index")
    check(index_on(conn, "part", ["message_id", "id"]), f"{path}: no part (message_id, id) index")
    parts = {}
    for mid, data in conn.execute("SELECT message_id, data FROM part ORDER BY message_id, id"):
        pd = json.loads(data)
        check(not {"id", "messageID", "sessionID"} & set(pd), f"{path}: part data repeats its ids")
        parts.setdefault(mid, []).append(pd)
    for (sid, parent) in conn.execute("SELECT id, parent_id FROM session ORDER BY id"):
        r.start(sid) if parent is None else r.start_child(sid, parent)
        for mid, data in conn.execute("SELECT id, data FROM message WHERE session_id = ? ORDER BY time_created, id", (sid,)):
            d = json.loads(data)
            if d["role"] == "user":
                texts = [p["text"] for p in parts.get(mid, []) if p["type"] == "text" and not p.get("synthetic") and not p.get("ignored")]
                text = strip_tag("\n\n".join(texts), "system-reminder").strip()
                if text:
                    r.add(Ev("prompt", text))
                continue
            check(d["role"] == "assistant", f"{path}: message {mid} role {d['role']}")
            if d.get("summary") is True:
                continue  # a compaction summary
            for pd in parts.get(mid, []):
                if pd["type"] == "reasoning":
                    r.add(Ev("thinking", pd["text"]))
                elif pd["type"] == "text" and not pd.get("synthetic"):
                    r.add(Ev("reply", pd["text"]))
                elif pd["type"] == "tool":
                    st = pd["state"]
                    check(st["status"] in ("pending", "running", "completed", "error"), f"{path}: tool status {st['status']}")
                    exit_code = (st.get("metadata") or {}).get("exit") or 0
                    text = st.get("output", "") if st["status"] == "completed" else st.get("error", "")
                    oc_tool(r, pd["tool"], st, st["status"] == "error" or exit_code != 0, text)


def read_opencode_v2(conn, r):
    for t, cols in OC_COLUMNS.items():
        check(columns(conn, t) == cols, f"opencode {t} columns {columns(conn, t)} != {cols}")
    v2 = columns(conn, "session_v2")
    check(all(c in v2 for c in OC_V2_REQUIRED), f"opencode session_v2 lacks {[c for c in OC_V2_REQUIRED if c not in v2]}")
    pk = [r_[1] for r_ in sorted(conn.execute("PRAGMA table_info(session_part)"), key=lambda x: x[5]) if r_[5]]
    check(pk == ["message_id", "ordinal"], f"opencode session_part PK {pk}")
    uniq = [ix for ix in conn.execute("PRAGMA index_list(session_message)") if ix[2]]
    check(any([c[2] for c in conn.execute(f"PRAGMA index_info('{ix[1]}')")] == ["session_id", "seq"] for ix in uniq),
          "opencode session_message has no UNIQUE(session_id, seq)")
    types = {t for (t,) in conn.execute("SELECT DISTINCT type FROM session_message")}
    allowed = {"user", "assistant", "synthetic", "system", "shell", "skill", "compaction", "idle", "agent-switched", "model-switched", "location-switched"}
    check(types <= allowed, f"opencode unknown message types {types - allowed}")
    parts = {}
    for mid, ptype, data in conn.execute("SELECT message_id, type, data FROM session_part ORDER BY message_id, ordinal"):
        d = json.loads(data)
        check(d["type"] == ptype, f"opencode part type column {ptype} != data.type {d['type']}")
        parts.setdefault(mid, []).append(d)
    for (sid, parent) in conn.execute("SELECT id, parent_id FROM session_v2 ORDER BY id"):
        r.start(sid) if parent is None else r.start_child(sid, parent)
        for mid, typ, data in conn.execute("SELECT id, type, data FROM session_message WHERE session_id = ? ORDER BY seq", (sid,)):
            d = json.loads(data)
            check("id" not in d and "type" not in d, f"opencode {mid}: data repeats id/type")
            if typ == "user":
                r.add(Ev("prompt", d["text"]))
            elif typ == "assistant":
                if mid in parts:
                    check(d["content"] == [], f"opencode {mid}: split message with inline content")
                for pd in parts.get(mid) or d["content"]:
                    if pd["type"] == "reasoning":
                        r.add(Ev("thinking", pd["text"]))
                    elif pd["type"] == "text":
                        r.add(Ev("reply", pd["text"]))
                    else:
                        st = pd["state"]
                        if st["status"] in ("completed", "error"):
                            check(st.get("content") or st["status"] == "error", f"opencode {mid}: completed tool without content")
                        oc_tool(r, pd["name"], st, st["status"] == "error", "\n".join(c.get("text", "") for c in st.get("content") or []))


# ---------------------------------------------------------------------------
# Antigravity
# ---------------------------------------------------------------------------

AG_COLUMNS = ["conversation_id", "title", "preview", "step_count", "last_modified_time", "workspace_uris", "status", "source", "project_id",
              "agent_name", "parent_conversation_id", "nesting_depth", "battle_id", "winning_conversation_id", "not_fully_idle", "killed",
              "last_user_input_time", "last_user_input_step_index", "app_data_dir", "raw_summary", "group_id"]


def ag_prompt(content):
    text = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", content, flags=re.S)
    text = re.sub(r"<USER_SETTINGS_CHANGE>.*?</USER_SETTINGS_CHANGE>", "", text, flags=re.S)
    return re.sub(r"</?USER_REQUEST>", "", text).strip()


def ag_check_logs(brain):
    logs = os.path.join(brain, ".system_generated", "logs")
    full = os.path.join(logs, "transcript_full.jsonl")
    lines = jsonl(full)
    compact = jsonl(os.path.join(logs, "transcript.jsonl"))
    check(len(lines) == len(compact), f"{brain}: transcript.jsonl has {len(compact)} lines, transcript_full.jsonl {len(lines)}")
    for a, b in zip(lines, compact):
        check(a["step_index"] == b["step_index"], f"{brain}: transcript line order differs")
        check("truncated_fields" not in a, f"{brain}: truncated_fields in transcript_full")
    idx = [x["step_index"] for x in lines]
    check(idx == sorted(set(idx)), f"{brain}: step_index not strictly increasing")
    for name in ("transcript_full", "transcript"):
        chunks = sorted(glob.glob(os.path.join(logs, "chunks", name, "*.jsonl")))
        data = b"".join(open(c, "rb").read() for c in chunks)
        check(data == open(os.path.join(logs, f"{name}.jsonl"), "rb").read(), f"{brain}: chunks/{name} do not concatenate to {name}.jsonl")
        check(all(os.path.getsize(c) == 102400 for c in chunks[:-1]), f"{brain}: chunk other than the last is not 102400 bytes")
    return lines


def read_antigravity(home):
    r = Reader()
    g = os.path.join(home, ".gemini")
    rows = {}
    for app in ("antigravity", "antigravity-cli"):
        db = os.path.join(g, app, "conversation_summaries.db")
        if not os.path.exists(db):
            continue
        conn = ro(db)
        check(conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal", f"{db} is not in WAL mode")
        check(columns(conn, "conversation_summaries") == AG_COLUMNS, f"{db}: conversation_summaries columns differ from the research DDL")
        check(conn.execute("SELECT version FROM search_schema_version").fetchone()[0] == 3, f"{db}: search_schema_version != 3")
        for row in conn.execute("SELECT conversation_id, step_count, nesting_depth, parent_conversation_id, source, title FROM conversation_summaries"):
            cid, steps, depth, parent, source, title = row
            brain = os.path.join(g, app, "brain", cid)
            if os.path.isdir(brain):
                rows[cid] = (app, steps, depth, parent, title)
            elif steps:
                check(source == "CORTEX_TRAJECTORY_SOURCE_CLI" and os.path.isdir(os.path.join(g, "antigravity-cli", "brain", cid)),
                      f"{db}: row {cid} has steps but no brain directory")
        conn.close()
    for cid, (app, steps, depth, parent, title) in sorted(rows.items()):
        root = os.path.join(g, app)
        brain = os.path.join(root, "brain", cid)
        lines = ag_check_logs(brain)
        check(steps >= lines[-1]["step_index"] + 1, f"{cid}: step_count {steps} < last step_index + 1")
        if depth or parent:
            check(depth == 1 and os.path.exists(os.path.join(root, "brain", parent, ".system_generated", "subagents", f"{cid}.json")),
                  f"{cid}: subagent without parent's subagents/{cid}.json")
            r.start_child(cid, parent)
        else:
            pb = os.path.join(root, "annotations", f"{cid}.pbtxt")
            check(os.path.exists(pb) and open(pb).read().startswith(f'title: "{title}"'), f"{cid}: annotation missing or title differs")
            for md in glob.glob(os.path.join(brain, "*.md")):
                meta = json.load(open(md + ".metadata.json"))
                check(set(meta) == {"summary", "updatedAt", "requestFeedback", "userFacing"}, f"{md}: metadata keys {set(meta)}")
            r.start(cid)
        pending = []
        for ln in lines:
            t, src = ln["type"], ln["source"]
            if t == "USER_INPUT" and src == "USER_EXPLICIT":
                check(not pending, f"{cid}: tool calls without GENERIC results before a prompt")
                r.add(Ev("prompt", ag_prompt(ln["content"])))
            elif t == "PLANNER_RESPONSE":
                if ln.get("thinking"):
                    r.add(Ev("thinking", ln["thinking"]))
                if ln.get("content"):
                    r.add(Ev("reply", ln["content"]))
                for c in ln.get("tool_calls") or []:
                    args = {k: json.loads(v) for k, v in c["args"].items()}
                    paths = [args["Path"]] if "Path" in args else []
                    paths += words_with_slash(args.get("CommandLine", ""))
                    r.add(Ev("tool_call", c["name"] + " " + json.dumps(args, ensure_ascii=False), paths))
                    pending.append(c)
            elif t == "GENERIC":
                check(bool(pending), f"{cid}: GENERIC line without a pending tool call")
                if pending:
                    pending.pop(0)
                # agy 1.6.x marks a failed command only with a nonzero exit_code.
                r.add(Ev("tool_result", ln.get("content", ""), is_error=ln["status"] == "ERROR" or bool(ln.get("error")) or bool(ln.get("exit_code"))))
            elif t in ("SYSTEM_MESSAGE", "CHECKPOINT"):
                check(src in ("SYSTEM", "SYSTEM_SDK"), f"{cid}: {t} from {src}")
                # A subagent's delegated task: a message its parent sent.
                m = re.search(r"\[Message\] \S+ sender=(\S+) \S+ content=(.*)\n</SYSTEM_MESSAGE>", ln.get("content", ""), re.S)
                if t == "SYSTEM_MESSAGE" and parent and m and m.group(1) == parent:
                    r.add(Ev("prompt", m.group(2).strip()))
    return r


READERS = {"claude": read_claude, "codex": read_codex, "opencode": read_opencode, "antigravity": read_antigravity}
DIRS = {"claude": [".claude"], "codex": [".codex"], "opencode": [".local/share/opencode"], "antigravity": [".gemini"]}


def raw_contains(home, harness, term):
    needle = term.encode()
    for d in DIRS[harness]:
        for dp, _, fs in os.walk(os.path.join(home, d)):
            for fn in fs:
                with open(os.path.join(dp, fn), "rb") as fh:
                    if needle in fh.read():
                        return True
    return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="Validate gen_history.py output.")
    ap.add_argument("--home", required=True)
    ap.add_argument("--golden-ref", help="committed golden.json that <home>/golden.json must equal")
    args = ap.parse_args(argv)
    manifest = json.load(open(os.path.join(args.home, "manifest.json")))
    data, kids, parents = {}, {}, {}
    for h, want in manifest["harnesses"].items():
        before = len(FAILS)
        r = READERS[h](args.home)
        data[h] = r.sessions
        kids[h], parents[h] = r.children, r.parents
        for cid, parent in r.parents.items():
            check(parent in r.sessions, f"{h}: subagent {cid} of unknown session {parent}")
        # The manifest counts subagents behind task tools and per-session ones; golden Claude adds a 1.x agent file.
        check(len(r.children) >= want.get("subagent_sessions", 0), f"{h}: read back {len(r.children)} subagent sessions < manifest {want.get('subagent_sessions')}")
        got = {"sessions": len(r.sessions), "turns": sum(len(t) for t in r.sessions.values()), "by_kind": {k: 0 for k in KINDS}}
        for turns in r.sessions.values():
            for turn in turns:
                for ev in turn:
                    got["by_kind"][ev.kind] += 1
        got["events"] = sum(got["by_kind"].values())
        for k in ("sessions", "turns", "events", "by_kind"):
            check(got[k] == want[k], f"{h}: {k} read back {got[k]} != manifest {want[k]}")
        print(f"{h:12} sessions={got['sessions']} turns={got['turns']} events={got['events']} subagents={len(r.children)} {'ok' if len(FAILS) == before else 'FAILED'}")
    gpath = os.path.join(args.home, "golden.json")
    if os.path.exists(gpath):
        golden = json.load(open(gpath))
        if args.golden_ref:
            check(golden == json.load(open(args.golden_ref)), f"{gpath} differs from {args.golden_ref}")

        def at(h, sid, turn, event):
            try:
                return data[h][sid][turn - 1][event - 1]
            except (KeyError, IndexError):
                return None

        def hits(term, src=data):
            return [(h, sid, ti, ei, ev.kind) for h, ss in src.items() for sid, turns in ss.items()
                    for ti, turn in enumerate(turns, 1) for ei, ev in enumerate(turn, 1) if term in ev.text]

        for s in golden["sessions"]:
            if s["harness"] in data:
                turns = data[s["harness"]].get(s["id"])
                check(turns is not None and [[e.kind for e in t] for t in turns] == [t["kinds"] for t in s["turns"]],
                      f"golden session {s['harness']}/{s['id']}: turn shapes differ")
        for t in golden["terms"]:
            if t["harness"] in data:
                check(hits(t["term"]) == [(t["harness"], t["session"], t["turn"], t["event"], t["kind"])],
                      f"golden term {t['term']}: found at {hits(t['term'])}")
        for st in golden["shared_terms"]:
            want = sorted((x["harness"], x["session"], x["turn"], x["event"], x["kind"]) for x in st["hits"] if x["harness"] in data)
            check(sorted(hits(st["term"])) == want, f"shared term {st['term']}: found at {hits(st['term'])}")
        for a in golden["absent_terms"]:
            if a["harness"] in data:
                check(raw_contains(args.home, a["harness"], a["term"]), f"decoy {a['term']} ({a['where']}) was never written")
                check(hits(a["term"]) == [] and hits(a["term"], kids) == [], f"decoy {a['term']} ({a['where']}) reached events: {hits(a['term'])} {hits(a['term'], kids)}")
        for cs in golden.get("child_sessions", []):
            h = cs["harness"]
            if h in data:
                turns = kids[h].get(cs["id"])
                check(turns is not None and parents[h].get(cs["id"]) == cs["parent"] and [[e.kind for e in t] for t in turns] == [t["kinds"] for t in cs["turns"]],
                      f"golden child session {h}/{cs['id']}: missing, wrong parent or turn shapes differ")
        for a in golden.get("subagent_terms", []):
            if a["harness"] in data:
                check(hits(a["term"]) == [], f"subagent term {a['term']} ({a['where']}) reached main-agent events: {hits(a['term'])}")
                check(hits(a["term"], kids) == [(a["harness"], a["session"], a["turn"], a["event"], a["kind"])],
                      f"subagent term {a['term']}: found in children at {hits(a['term'], kids)}")
        for ep in golden["edited_paths"]:
            h = ep["harness"]
            if h not in data:
                continue
            found = sorted((sid, ti, ei) for sid, turns in data[h].items() for ti, turn in enumerate(turns, 1)
                           for ei, ev in enumerate(turn, 1) if ev.kind == "tool_call" and any(ep["match"] in p for p in ev.paths))
            want = sorted((c["session"], c["turn"], c["event"]) for c in ep["calls"])
            check(found == want and len(found) == ep["k"], f"{h}: path {ep['match']} named by {found}, want {want}")
        for fp in golden["fail_then_pass"]:
            h = fp["harness"]
            if h not in data:
                continue
            for phase in ("fail", "pass"):
                call = at(h, fp["session"], fp["turn"], fp[phase]["call"])
                res = at(h, fp["session"], fp["turn"], fp[phase]["result"])
                check(call is not None and call.kind == "tool_call" and fp["command"] in call.text, f"{h}: {phase} call position wrong")
                check(res is not None and res.kind == "tool_result" and res.is_error == fp[phase]["is_error"], f"{h}: {phase} result flag wrong")
        print(f"golden       {len(golden['terms'])} terms, {len(golden['absent_terms'])} decoys, "
              f"{len(golden.get('child_sessions', []))} child sessions, {len(golden.get('subagent_terms', []))} subagent terms, "
              f"{len(golden['edited_paths'])} edited paths, {len(golden['fail_then_pass'])} fail-then-pass")
    for m in FAILS[:50]:
        print("FAIL", m)
    if FAILS:
        print(f"{len(FAILS)} failures")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
