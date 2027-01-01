"""Regenerates home/.gemini/antigravity/conversation_summaries.db, the synthetic fixture for
the Antigravity adapter. Schema from jlreyes/agent-history-skills data-model.md (observed on real
installs), including the FTS5 table with `prefix=` that bsqlite cannot write.

Run from the repo root: python3 -I tests/fixtures/antigravity/make_summaries_db.py
"""

import os
import sqlite3

PATH = "tests/fixtures/antigravity/home/.gemini/antigravity/conversation_summaries.db"

DDL = """
CREATE TABLE `conversation_summaries` (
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
);
CREATE TABLE conversation_parents(conversation_id TEXT PRIMARY KEY, parent_id TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE search_schema_version(version INTEGER NOT NULL);
INSERT INTO search_schema_version VALUES (3);
CREATE VIRTUAL TABLE conversations_fts USING fts5(
  conversation_id UNINDEXED, chunk_index UNINDEXED,
  chunk_first_step UNINDEXED, chunk_last_step UNINDEXED,
  last_modified_time UNINDEXED, step_count UNINDEXED,
  last_step_created_at UNINDEXED, archived UNINDEXED,
  user_step_byte_offsets UNINDEXED, agent_step_byte_offsets UNINDEXED,
  title, workspace, project, user_body, agent_body,
  tokenize = 'unicode61 remove_diacritics 2', prefix = '1 2 3'
);
"""

COLS = "conversation_id,title,preview,step_count,last_modified_time,workspace_uris,status,source,project_id,agent_name,parent_conversation_id,nesting_depth,last_user_input_time,last_user_input_step_index,app_data_dir"
ROWS = [
    ("7d0f2c1e-9b8a-4c3d-8e2f-1a2b3c4d5e6f", "Fix failing math test", "Fix the failing test in src/math.ts", 16,
     "2026-12-01 10:01:08.123456+00:00", '["file:///home/dev/my%20repo","file:///home/dev/other"]',
     "CASCADE_RUN_STATUS_RUNNING", "", "", "", "", 0, "2026-12-01 10:01:00+00:00", 10, "antigravity"),
    ("5a5a5a5a-1111-4222-8333-444444444444", "", "", 3,
     "2026-12-01 10:00:07+00:00", '["file:///home/dev/my%20repo"]',
     "CASCADE_RUN_STATUS_IDLE", "", "", "research", "7d0f2c1e-9b8a-4c3d-8e2f-1a2b3c4d5e6f", 1,
     "0001-01-01 00:00:00+00:00", -1, "antigravity"),
]

if os.path.exists(PATH):
    os.remove(PATH)
db = sqlite3.connect(PATH)
db.executescript(DDL)
db.executemany(f"INSERT INTO conversation_summaries({COLS}) VALUES ({','.join('?' * 15)})", ROWS)
db.execute(
    "INSERT INTO conversations_fts(conversation_id, chunk_index, title, workspace) VALUES (?, -1, ?, ?)",
    (ROWS[0][0], ROWS[0][1], "my repo"),
)
db.commit()
db.close()
