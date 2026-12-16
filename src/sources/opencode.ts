import { readFile, readdir, stat } from "node:fs/promises";
import { homedir } from "node:os";
import { basename, dirname, join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import {
  describeInput, describeOutput, type NormalizedMessage, type NormalizedSession, type SourceAdapter, type SourceUnit,
  sessionKey, toolText,
} from "../history/model.js";
import { firstPrompt } from "./claude.js";
import { arr, obj, str, walkFiles } from "./files.js";

// OpenCode history comes in three layouts, and an upgraded machine can hold all of them:
//   v2.2+      <data>/opencode.db tables session_v2, session_message, session_part
//   v1.2–1.19  the same file, tables session, message, part (kept after the v2 migration)
//   ≤ v1.1     JSON files under <data>/storage/ (kept after the v1.2 import)
// The newest copy of a session wins. The database is opened read-only.

type Row = Record<string, unknown>;
const DB_UNIT = "#";
const iso = (ms: unknown) => (typeof ms === "number" ? new Date(ms).toISOString() : undefined);
const json = (text: unknown): Record<string, unknown> => {
  try {
    return obj(JSON.parse(String(text))) ?? {};
  } catch {
    return {};
  }
};

export function opencodeAdapter(
  dataDir = join(process.env.XDG_DATA_HOME ?? join(homedir(), ".local", "share"), "opencode"),
): SourceAdapter {
  const dbPath = process.env.OPENCODE_DB ? join(dataDir, process.env.OPENCODE_DB) : join(dataDir, "opencode.db");
  const storage = join(dataDir, "storage");
  return {
    name: "opencode",
    async discover() {
      const units: SourceUnit[] = [];
      const inDb = new Set<string>();
      if (await exists(dbPath)) {
        withDb(dbPath, (db) => {
          const tables = new Set(db.prepare("SELECT name FROM sqlite_master WHERE type = 'table'").all().map((r) => String(r.name)));
          if (tables.has("session_v2")) {
            for (const row of db.prepare(`SELECT s.id, s.time_updated,
                (SELECT MAX(time_updated) FROM session_message m WHERE m.session_id = s.id) AS latest,
                (SELECT COUNT(*) FROM session_message m WHERE m.session_id = s.id) AS n FROM session_v2 s`).all()) {
              inDb.add(String(row.id));
              units.push({ source: "opencode", locator: `${dbPath}${DB_UNIT}v2:${String(row.id)}`, fingerprint: `${String(row.time_updated)}:${String(row.latest)}:${String(row.n)}` });
            }
          }
          if (tables.has("session") && tables.has("message")) {
            for (const row of db.prepare(`SELECT s.id, s.time_updated,
                (SELECT MAX(time_updated) FROM message m WHERE m.session_id = s.id) AS latest FROM session s`).all()) {
              if (inDb.has(String(row.id))) continue;
              inDb.add(String(row.id));
              units.push({ source: "opencode", locator: `${dbPath}${DB_UNIT}v1:${String(row.id)}`, fingerprint: `${String(row.time_updated)}:${String(row.latest)}` });
            }
          }
        });
      }
      for (const path of await walkFiles(join(storage, "session"), (p) => p.endsWith(".json"), 1)) {
        const id = basename(path, ".json");
        if (inDb.has(id)) continue;
        const [file, messages] = await Promise.all([stat(path).catch(() => undefined), stat(join(storage, "message", id)).catch(() => undefined)]);
        if (file) units.push({ source: "opencode", locator: path, fingerprint: `${file.size}:${file.mtimeMs}:${messages?.mtimeMs ?? 0}` });
      }
      return units;
    },
    async load(unit) {
      const at = unit.locator.lastIndexOf(DB_UNIT);
      if (at > 0 && /^v[12]:/.test(unit.locator.slice(at + 1))) {
        const [layout, id] = [unit.locator.slice(at + 1, at + 3), unit.locator.slice(at + 4)];
        const session = withDb(unit.locator.slice(0, at), (db) => (layout === "v2" ? readV2(db, id) : readV1Table(db, id)));
        return session ? [session] : [];
      }
      const session = await readJsonStorage(dirname(dirname(dirname(unit.locator))), unit.locator);
      return session ? [session] : [];
    },
  };
}

async function exists(path: string) {
  return stat(path).then(() => true, () => false);
}

function withDb<T>(path: string, work: (db: DatabaseSync) => T): T {
  const db = new DatabaseSync(path, { readOnly: true });
  try {
    db.exec("PRAGMA busy_timeout = 5000");
    return work(db);
  } finally {
    db.close();
  }
}

/** Accumulates messages and pairs tool calls with their results. */
class Builder {
  readonly messages: NormalizedMessage[] = [];
  user(id: string, text: string, timestamp: string | undefined) {
    if (text.trim()) this.messages.push({ nativeId: id, role: "user", text: text.trim(), timestamp });
  }
  assistant(id: string, text: string, timestamp: string | undefined) {
    if (!text.trim()) return;
    const previous = this.messages.at(-1);
    if (previous?.role === "assistant" && previous.nativeId === id) {
      this.messages[this.messages.length - 1] = { ...previous, text: `${previous.text}\n\n${text.trim()}` };
    } else {
      this.messages.push({ nativeId: id, role: "assistant", text: text.trim(), timestamp });
    }
  }
  tool(id: string, name: string, input: unknown, output: unknown, isError: boolean, timestamp: string | undefined) {
    this.messages.push({
      nativeId: id, role: "tool", toolName: name, isError, timestamp,
      text: toolText(name, describeInput(input), describeOutput(output), isError),
    });
  }
}

function finish(
  builder: Builder,
  session: { id: string; directory?: string | undefined; title?: string | undefined; created?: unknown; updated?: unknown; parentId?: string | undefined; forkId?: string | undefined },
): NormalizedSession | undefined {
  if (builder.messages.length === 0) return undefined;
  const lineage = session.parentId
    ? { parentKey: sessionKey("opencode", session.parentId), relation: "subagent" as const }
    : session.forkId ? { parentKey: sessionKey("opencode", session.forkId), relation: "fork" as const } : {};
  return {
    source: "opencode",
    nativeId: session.id,
    project: session.directory,
    title: session.title ?? firstPrompt(builder.messages),
    createdAt: iso(session.created),
    updatedAt: iso(session.updated),
    messages: builder.messages,
    ...lineage,
  };
}

function readV2(db: DatabaseSync, id: string): NormalizedSession | undefined {
  const session = db.prepare("SELECT id, parent_id, fork_session_id, directory, title, time_created, time_updated FROM session_v2 WHERE id = ?").get(id);
  if (!session) return undefined;
  const parts = new Map<string, Row[]>();
  for (const part of db.prepare("SELECT message_id, data FROM session_part WHERE session_id = ? ORDER BY message_id, ordinal").all(id)) {
    const key = String(part.message_id);
    parts.set(key, [...(parts.get(key) ?? []), json(part.data)]);
  }
  const builder = new Builder();
  for (const row of db.prepare("SELECT id, type, time_created, data FROM session_message WHERE session_id = ? ORDER BY seq").all(id)) {
    const messageId = String(row.id);
    const data = json(row.data);
    const timestamp = iso(row.time_created);
    switch (row.type) {
      case "user":
        builder.user(messageId, str(data.text) ?? "", timestamp);
        break;
      case "assistant": {
        // Newer rows keep content in session_part; migrated and older rows keep it inline.
        const content = [...(parts.get(messageId) ?? []), ...arr(data.content).map(obj).filter((c) => c !== undefined)];
        for (const item of content) {
          if (item.type === "text") builder.assistant(messageId, str(item.text) ?? "", timestamp);
          else if (item.type === "tool") {
            const state = obj(item.state) ?? {};
            const isError = state.status === "error";
            builder.tool(str(item.id) ?? `${messageId}:tool`, str(item.name) ?? "tool", state.input,
              isError ? state.error ?? state.content : state.content, isError, timestamp);
          }
        }
        break;
      }
      case "shell": {
        const exit = typeof data.exit === "number" ? data.exit : undefined;
        builder.tool(messageId, "shell", str(data.command) ?? "", data.output, exit !== undefined && exit !== 0, timestamp);
        break;
      }
      default:
        // synthetic, system, skill, idle, compaction and *-switched rows are not conversation text.
        break;
    }
  }
  return finish(builder, {
    id, directory: str(session.directory), title: str(session.title), created: session.time_created,
    updated: session.time_updated, parentId: str(session.parent_id), forkId: str(session.fork_session_id),
  });
}

/** Shared by the v1 tables and the JSON files, which store the same message and part shapes. */
function buildV1(messages: readonly { id: string; data: Record<string, unknown>; parts: readonly Record<string, unknown>[] }[]): Builder {
  const builder = new Builder();
  for (const { id, data, parts } of messages) {
    const timestamp = iso(obj(data.time)?.created);
    const visibleText = parts.filter((p) => p.type === "text" && p.synthetic !== true && p.ignored !== true)
      .map((p) => str(p.text) ?? "").join("\n\n");
    if (data.role === "user") {
      builder.user(id, visibleText, timestamp);
      continue;
    }
    if (data.role !== "assistant") continue;
    for (const part of parts) {
      if (part.type === "text" && part.synthetic !== true && part.ignored !== true) builder.assistant(id, str(part.text) ?? "", timestamp);
      else if (part.type === "tool") {
        const state = obj(part.state) ?? {};
        const isError = state.status === "error";
        builder.tool(str(part.callID) ?? str(part.id) ?? `${id}:tool`, str(part.tool) ?? "tool", state.input,
          isError ? state.error : state.output, isError, timestamp);
      }
    }
  }
  return builder;
}

function readV1Table(db: DatabaseSync, id: string): NormalizedSession | undefined {
  const session = db.prepare("SELECT id, data, time_created, time_updated FROM session WHERE id = ?").get(id);
  if (!session) return undefined;
  const info = json(session.data);
  const parts = new Map<string, Record<string, unknown>[]>();
  for (const part of db.prepare("SELECT message_id, data FROM part WHERE session_id = ? ORDER BY id").all(id)) {
    const key = String(part.message_id);
    parts.set(key, [...(parts.get(key) ?? []), json(part.data)]);
  }
  const messages = db.prepare("SELECT id, data FROM message WHERE session_id = ? ORDER BY time_created, id").all(id)
    .map((row) => ({ id: String(row.id), data: json(row.data), parts: parts.get(String(row.id)) ?? [] }));
  return finish(buildV1(messages), {
    id, directory: str(info.directory), title: str(info.title), created: session.time_created,
    updated: session.time_updated, parentId: str(info.parentID),
  });
}

async function readJsonStorage(storage: string, sessionPath: string): Promise<NormalizedSession | undefined> {
  const info = json(await readFile(sessionPath, "utf8"));
  const id = str(info.id) ?? basename(sessionPath, ".json");
  const readDir = async (dir: string) => {
    const names = await readdir(dir).catch(() => [] as string[]);
    return Promise.all(names.filter((n) => n.endsWith(".json")).sort().map(async (n) => json(await readFile(join(dir, n), "utf8"))));
  };
  const rows = await readDir(join(storage, "message", id));
  rows.sort((a, b) => Number(obj(a.time)?.created ?? 0) - Number(obj(b.time)?.created ?? 0));
  const messages = await Promise.all(rows.map(async (data) => ({
    id: str(data.id) ?? "", data, parts: await readDir(join(storage, "part", str(data.id) ?? "")),
  })));
  const time = obj(info.time);
  return finish(buildV1(messages.filter((m) => m.id)), {
    id, directory: str(info.directory), title: str(info.title), created: time?.created, updated: time?.updated,
    parentId: str(info.parentID),
  });
}
