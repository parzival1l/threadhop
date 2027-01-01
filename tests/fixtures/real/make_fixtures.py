"""Builds tests/fixtures/real/ from history written by the real CLIs.

The history came from Claude Code 2.1.358, Codex 0.180.0, OpenCode 1.19.6 and Antigravity agy
1.6.7 run against a scripted fake model in a throwaway HOME (paths are /tmp/th-real/...). Each
CLI got the same prompts (pq<harness><letter>); replies, thinking and subagent text carry the
words rq/tq/sq<harness><letter>. AGENTS.md and CLAUDE.md held agentsmdsecretword and
claudemdsecretword, which must never show up as events.

What this script changes, to keep the fixtures small:
- In JSONL lines, strings longer than LONG bytes keep their first HEAD bytes, plus every line
  that holds one of MARKERS (so the tests can still prove that injected context is dropped),
  and end with a `[cut N bytes]` note. Claude records other than user/assistant also keep only
  the first few items of long arrays. Keys and record types stay as written.
- Claude `subagents/` files, which the adapter must never read, keep only the first few items of
  long arrays in every record.
- OpenCode databases keep the `project`, `migration`, `session*`, `message` and `part` tables
  (with their indexes) and drop the others, which ThreadHop never reads, and use 1 KB pages.
  Every database is vacuumed and checkpointed in WAL mode, leaving no -wal file.
- opencode/wal/ is the history before the last prompt (pqopencoded), plus a -wal file whose
  frames add that prompt's message and part rows, as a live OpenCode leaves them.
- Codex and Antigravity keep the main sessions and the subagent sessions; Claude keeps the
  subagents/ files (which the adapter must skip). Other files are left out.

Run from the repo root: python3 -I tests/fixtures/real/make_fixtures.py HISTORY_DIR
where HISTORY_DIR holds final/ and pre-incremental/ homes.
"""

import glob
import json
import os
import shutil
import sqlite3
import sys

OUT = "tests/fixtures/real"
LONG = 800
HEAD = 200
MARKERS = ("secretword", "task-notification", "skills_instructions", "model_switch",
           "subagent_notification", "ADDITIONAL_METADATA", "USER_SETTINGS_CHANGE", "tokens left")


def cut(s):
    if len(s.encode()) <= LONG:
        return s
    keep = [s[:HEAD]]
    keep += [l for l in s[HEAD:].split("\n") if any(m in l for m in MARKERS)]
    return "\n".join(keep) + f"\n[cut {len(s.encode())} bytes]"


def shrink(v, arrays):
    if isinstance(v, str):
        return cut(v)
    if isinstance(v, list):
        items = v[:3] if arrays and len(v) > 3 else v
        return [shrink(x, arrays) for x in items]
    if isinstance(v, dict):
        return {k: shrink(x, arrays) for k, x in v.items()}
    return v


def jsonl(src, dst, claude=False):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(src, encoding="utf-8") as f, open(dst, "w", encoding="utf-8") as o:
        for line in f:
            if not line.strip():
                continue
            rec = json.loads(line)
            arrays = claude and ("/subagents/" in src or rec.get("type") not in ("user", "assistant"))
            o.write(json.dumps(shrink(rec, arrays), ensure_ascii=False, separators=(",", ":")) + "\n")


def slim_db(src, dst, opencode=False):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    db = sqlite3.connect(dst)
    if opencode:
        keep = ("project", "migration", "message", "part")
        names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
        db.execute("PRAGMA foreign_keys=OFF")
        for t in names:
            if t not in keep and not t.startswith("session"):
                db.execute(f'DROP TABLE "{t}"')
    db.commit()
    if opencode:
        # Small pages: most of these tables are empty, and each takes at least a page.
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA page_size=1024")
    db.execute("VACUUM")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    for s in ("-wal", "-shm"):
        if os.path.exists(dst + s):
            os.remove(dst + s)


def opencode_wal(pre, final, dst_dir):
    """pre's rows in the main file; final's extra message/part rows only in -wal."""
    os.makedirs(dst_dir, exist_ok=True)
    work = dst_dir + "/work.db"
    shutil.copyfile(pre, work)
    db = sqlite3.connect(work, isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.execute("ATTACH ? AS f", (final,))
    db.execute("BEGIN")
    db.execute("INSERT INTO message SELECT * FROM f.message WHERE id NOT IN (SELECT id FROM main.message)")
    db.execute("INSERT INTO part SELECT * FROM f.part WHERE id NOT IN (SELECT id FROM main.part)")
    db.execute("UPDATE session SET time_updated = (SELECT time_updated FROM f.session s WHERE s.id = session.id)")
    db.execute("COMMIT")
    db.execute("DETACH f")
    # Copy while the connection is open: the commit is still only in -wal.
    shutil.copyfile(work, dst_dir + "/opencode.db")
    shutil.copyfile(work + "-wal", dst_dir + "/opencode.db-wal")
    db.close()
    for s in ("", "-wal", "-shm"):
        if os.path.exists(work + s):
            os.remove(work + s)


def main():
    hist = sys.argv[1]
    fin, pre = f"{hist}/final", f"{hist}/pre-incremental"
    for h in ("claude", "codex", "opencode", "antigravity"):
        shutil.rmtree(f"{OUT}/{h}", ignore_errors=True)

    root = f"{fin}/.claude/projects"
    for p in sorted(glob.glob(f"{root}/**/*.jsonl", recursive=True)):
        jsonl(p, f"{OUT}/claude/{os.path.relpath(p, root)}", claude=True)

    root = f"{fin}/.codex/sessions"
    for p in sorted(glob.glob(f"{root}/**/rollout-*.jsonl", recursive=True)):
        jsonl(p, f"{OUT}/codex/{os.path.relpath(p, root)}")

    slim_db(f"{fin}/.local/share/opencode/opencode.db", f"{OUT}/opencode/opencode.db", True)
    tmp = f"{OUT}/opencode/pre.db"
    slim_db(f"{pre}/.local/share/opencode/opencode.db", tmp, True)
    opencode_wal(tmp, f"{OUT}/opencode/opencode.db", f"{OUT}/opencode/wal")
    os.remove(tmp)

    root = f"{fin}/.gemini"
    for p in sorted(glob.glob(f"{root}/antigravity-cli/brain/*/.system_generated/logs/transcript_full.jsonl")):
        jsonl(p, f"{OUT}/antigravity/{os.path.relpath(p, root)}")
    slim_db(f"{root}/antigravity-cli/conversation_summaries.db", f"{OUT}/antigravity/antigravity-cli/conversation_summaries.db")


if __name__ == "__main__":
    main()
