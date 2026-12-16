import { mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { RELATIONS, ROLES, SOURCES } from "../history/model.js";

const list = (values: readonly string[]) => values.map((value) => `'${value}'`).join(", ");

// Schema version 1. Enum-like columns carry CHECK constraints built from the
// same constants the TypeScript model uses, so the two cannot drift.
const SCHEMA = `
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

-- One row per indexed file, or per session inside a source database.
CREATE TABLE IF NOT EXISTS units (
  locator TEXT PRIMARY KEY,
  source TEXT NOT NULL CHECK (source IN (${list(SOURCES)})),
  fingerprint TEXT NOT NULL,
  indexed_at TEXT NOT NULL,
  missing INTEGER NOT NULL DEFAULT 0 CHECK (missing IN (0, 1)),
  error TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
  key TEXT PRIMARY KEY,
  source TEXT NOT NULL CHECK (source IN (${list(SOURCES)})),
  native_id TEXT NOT NULL,
  locator TEXT NOT NULL REFERENCES units(locator) ON DELETE CASCADE,
  project TEXT,
  title TEXT,
  created_at TEXT,
  updated_at TEXT,
  parent_key TEXT,
  relation TEXT CHECK (relation IS NULL OR relation IN (${list(RELATIONS)})),
  message_count INTEGER NOT NULL,
  exchange_count INTEGER NOT NULL,
  revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS sessions_updated ON sessions(updated_at DESC);
CREATE INDEX IF NOT EXISTS sessions_parent ON sessions(parent_key);
CREATE INDEX IF NOT EXISTS sessions_locator ON sessions(locator);

CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY,
  session_key TEXT NOT NULL REFERENCES sessions(key) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  native_id TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN (${list(ROLES)})),
  exchange INTEGER NOT NULL,
  tool_name TEXT,
  is_error INTEGER NOT NULL DEFAULT 0 CHECK (is_error IN (0, 1)),
  timestamp TEXT,
  text TEXT NOT NULL,
  UNIQUE (session_key, seq),
  UNIQUE (session_key, native_id)
);
CREATE INDEX IF NOT EXISTS messages_exchange ON messages(session_key, exchange);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
  text, content='messages', content_rowid='id', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
  INSERT INTO messages_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
  INSERT INTO messages_fts(messages_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;

-- Bookmarks point at a message by native ID, not row ID, so they survive
-- reindexing. The excerpt keeps what the person saw even if the source changes.
CREATE TABLE IF NOT EXISTS bookmarks (
  id INTEGER PRIMARY KEY,
  session_key TEXT NOT NULL,
  message_native_id TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN (${list(ROLES)})),
  note TEXT,
  excerpt TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (session_key, message_native_id)
);
`;

export function openIndex(path: string): DatabaseSync {
  if (path !== ":memory:") mkdirSync(dirname(path), { recursive: true });
  const db = new DatabaseSync(path);
  db.exec("PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 5000;");
  db.exec(SCHEMA);
  db.prepare("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', '1')").run();
  return db;
}

/** Runs `work` in one transaction, rolling back if it throws. */
export function transaction<T>(db: DatabaseSync, work: () => T): T {
  db.exec("BEGIN IMMEDIATE");
  try {
    const result = work();
    db.exec("COMMIT");
    return result;
  } catch (error) {
    db.exec("ROLLBACK");
    throw error;
  }
}
