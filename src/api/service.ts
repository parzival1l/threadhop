import type { DatabaseSync } from "node:sqlite";
import { Either, ParseResult, Schema } from "effect";
import type { Indexer, ScanReport } from "../index/indexer.js";
import {
  ApiError, type Bookmark, LIMITS, type LineageNode, OPERATIONS, type OperationInput,
  type OperationName, type OperationResults, type ReadMessageView, type SessionSummary, VERSION,
} from "./contract.js";

type Row = Record<string, unknown>;
type Handlers = { [N in OperationName]: (input: OperationInput<N>) => OperationResults[N] | Promise<OperationResults[N]> };

const SESSION_COLUMNS = `s.key, s.source, s.native_id, s.title, s.project, s.created_at, s.updated_at, s.parent_key,
  s.relation, s.message_count, s.exchange_count, s.revision, u.missing,
  (SELECT COUNT(*) FROM sessions c WHERE c.parent_key = s.key) AS child_count`;
const SESSION_FROM = "sessions s JOIN units u ON u.locator = s.locator";

const clamp = (value: number | undefined, bounds: { default: number; max: number }) =>
  Math.min(value ?? bounds.default, bounds.max);
const nullable = (value: unknown) => (value == null ? null : String(value));

function toSummary(row: Row): SessionSummary {
  return {
    key: String(row.key),
    source: String(row.source) as SessionSummary["source"],
    nativeId: String(row.native_id),
    title: nullable(row.title),
    project: nullable(row.project),
    createdAt: nullable(row.created_at),
    updatedAt: nullable(row.updated_at),
    parentKey: nullable(row.parent_key),
    relation: (row.relation ?? null) as SessionSummary["relation"],
    messageCount: Number(row.message_count),
    exchangeCount: Number(row.exchange_count),
    childCount: Number(row.child_count ?? 0),
    revision: Number(row.revision),
    missing: Number(row.missing) === 1,
  };
}

const encodeCursor = (offset: number) => Buffer.from(JSON.stringify({ offset })).toString("base64url");
function decodeCursor(cursor: string | undefined): number {
  if (cursor === undefined) return 0;
  try {
    const value: unknown = JSON.parse(Buffer.from(cursor, "base64url").toString("utf8"));
    const offset = (value as { offset?: unknown }).offset;
    if (typeof offset === "number" && Number.isSafeInteger(offset) && offset >= 0) return offset;
  } catch {
    // Reported below.
  }
  throw new ApiError("invalid_input", "Invalid cursor. Pass the nextCursor value from the previous page unchanged.");
}

/** Turns free text into an FTS5 query: quoted phrases stay phrases, other words become prefix terms, all ANDed. */
export function ftsQuery(text: string): string {
  const terms: string[] = [];
  const phrase = /"([^"]*)"/g;
  for (const match of text.matchAll(phrase)) {
    const words = (match[1] ?? "").match(/[\p{L}\p{N}_]+/gu);
    if (words) terms.push(`"${words.join(" ")}"`);
  }
  for (const word of text.replace(phrase, " ").match(/[\p{L}\p{N}_]+/gu) ?? []) terms.push(`"${word}"*`);
  return terms.join(" ");
}

export interface ServiceOptions {
  readonly indexPath: string;
  /** Scan before reads when the last scan is older than this. Default 2000 ms. */
  readonly freshnessMs?: number;
  /** Called with bookmark IDs after one is added, edited, or removed, so open viewers can refresh. */
  readonly onBookmarksChange?: (ids: readonly number[]) => void;
}

export class HistoryService {
  private lastReport: ScanReport | undefined;
  readonly handlers: Handlers;

  constructor(private readonly db: DatabaseSync, private readonly indexer: Indexer, private readonly options: ServiceOptions) {
    this.handlers = {
      list_sessions: (input) => this.listSessions(input),
      search: (input) => this.search(input),
      read_session: (input) => this.readSession(input),
      session_lineage: (input) => this.lineage(input),
      add_bookmark: (input) => this.addBookmark(input),
      list_bookmarks: (input) => this.listBookmarks(input),
      remove_bookmark: (input) => this.removeBookmark(input),
      status: () => this.status(),
      refresh: () => this.refresh(),
    };
  }

  /** Validates `input` against the operation's schema, refreshes the index if stale, and runs it. */
  async call<N extends OperationName>(name: N, input: unknown): Promise<OperationResults[N]> {
    const operation = OPERATIONS[name] as (typeof OPERATIONS)[OperationName] | undefined;
    if (!operation) throw new ApiError("not_found", `Unknown operation: ${String(name)}`);
    const decoded = Schema.decodeUnknownEither(operation.input as Schema.Schema<unknown>, { onExcessProperty: "error" })(input ?? {});
    if (Either.isLeft(decoded)) {
      throw new ApiError("invalid_input", ParseResult.TreeFormatter.formatErrorSync(decoded.left));
    }
    if (name !== "refresh") await this.indexer.ensureFresh(this.options.freshnessMs ?? 2000);
    return (this.handlers[name] as (value: unknown) => OperationResults[N] | Promise<OperationResults[N]>)(decoded.right);
  }

  /** Resolves a session reference: exact key, then native ID, then a unique prefix of either. */
  resolveSession(ref: string): SessionSummary {
    const trimmed = ref.trim().replace(/^@/, "");
    const exact = this.db.prepare(`SELECT ${SESSION_COLUMNS} FROM ${SESSION_FROM} WHERE s.key = ?`).get(trimmed)
      ?? this.db.prepare(`SELECT ${SESSION_COLUMNS} FROM ${SESSION_FROM} WHERE s.native_id = ? ORDER BY s.parent_key IS NOT NULL LIMIT 1`).get(trimmed);
    if (exact) return toSummary(exact);
    if (trimmed.length < 4) throw new ApiError("not_found", `No session matches "${ref}". Use at least 4 characters of a key or ID.`);
    const pattern = `${trimmed.replace(/[\\%_]/g, (c) => `\\${c}`)}%`;
    const rows = this.db.prepare(`SELECT ${SESSION_COLUMNS} FROM ${SESSION_FROM}
      WHERE s.key LIKE ? ESCAPE '\\' OR s.native_id LIKE ? ESCAPE '\\' ORDER BY s.updated_at DESC LIMIT 6`).all(pattern, pattern);
    if (rows.length === 1 && rows[0]) return toSummary(rows[0]);
    if (rows.length === 0) throw new ApiError("not_found", `No session matches "${ref}". Use list_sessions or search to find one.`);
    throw new ApiError("ambiguous", `"${ref}" matches several sessions: ${rows.slice(0, 5).map((row) => String(row.key)).join(", ")}`);
  }

  private listSessions(input: OperationInput<"list_sessions">) {
    const limit = clamp(input.limit, LIMITS.listSessions);
    const offset = decodeCursor(input.cursor);
    const where: string[] = [];
    const params: (string | number)[] = [];
    if (input.source) { where.push("s.source = ?"); params.push(input.source); }
    if (input.project) { where.push("s.project LIKE ?"); params.push(`%${input.project}%`); }
    if (input.query) { where.push("(s.title LIKE ? OR s.key LIKE ?)"); params.push(`%${input.query}%`, `%${input.query}%`); }
    if (input.parent) { where.push("s.parent_key = ?"); params.push(this.resolveSession(input.parent).key); }
    else if (!input.includeChildren) where.push("s.parent_key IS NULL");
    const rows = this.db.prepare(`SELECT ${SESSION_COLUMNS} FROM ${SESSION_FROM}
      ${where.length ? `WHERE ${where.join(" AND ")}` : ""}
      ORDER BY COALESCE(s.updated_at, s.created_at) DESC, s.key LIMIT ? OFFSET ?`).all(...params, limit + 1, offset);
    return {
      sessions: rows.slice(0, limit).map(toSummary),
      ...(rows.length > limit ? { nextCursor: encodeCursor(offset + limit) } : {}),
    };
  }

  private search(input: OperationInput<"search">) {
    const match = ftsQuery(input.query);
    if (!match) throw new ApiError("invalid_input", "The search query needs at least one word.");
    const limit = clamp(input.limit, LIMITS.search);
    const offset = decodeCursor(input.cursor);
    const roles = input.roles?.length ? input.roles : ["user", "assistant"];
    const where = [`messages_fts MATCH ?`, `m.role IN (${roles.map(() => "?").join(", ")})`];
    const params: (string | number)[] = [match, ...roles];
    if (input.source) { where.push("s.source = ?"); params.push(input.source); }
    if (input.project) { where.push("s.project LIKE ?"); params.push(`%${input.project}%`); }
    if (input.session) { where.push("s.key = ?"); params.push(this.resolveSession(input.session).key); }
    const rows = this.db.prepare(`SELECT m.native_id, m.exchange, m.role, m.tool_name, m.timestamp,
        snippet(messages_fts, 0, '[', ']', '…', 24) AS snippet, s.key, s.source, s.title, s.project
      FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid JOIN sessions s ON s.key = m.session_key
      WHERE ${where.join(" AND ")}
      ORDER BY bm25(messages_fts), m.timestamp DESC, m.id LIMIT ? OFFSET ?`).all(...params, limit + 1, offset);
    return {
      hits: rows.slice(0, limit).map((row) => ({
        ref: `${String(row.key)}#${String(row.native_id)}`,
        session: { key: String(row.key), source: String(row.source) as SessionSummary["source"], title: nullable(row.title), project: nullable(row.project) },
        exchange: Number(row.exchange),
        role: String(row.role) as ReadMessageView["role"],
        toolName: nullable(row.tool_name),
        timestamp: nullable(row.timestamp),
        snippet: String(row.snippet).replace(/\s+/g, " ").trim(),
      })),
      ...(rows.length > limit ? { nextCursor: encodeCursor(offset + limit) } : {}),
    };
  }

  private readSession(input: OperationInput<"read_session">) {
    const session = this.resolveSession(input.session);
    if (input.last !== undefined && (input.from !== undefined || input.to !== undefined)) {
      throw new ApiError("invalid_input", "Pass either `last` or `from`/`to`, not both.");
    }
    const from = input.last !== undefined ? Math.max(1, session.exchangeCount - input.last + 1) : input.from ?? 0;
    const to = input.to ?? Number.MAX_SAFE_INTEGER;
    if (from > to) throw new ApiError("invalid_input", "`from` must not be greater than `to`.");
    const tools = input.tools ?? "summary";
    const rows = this.db.prepare(`SELECT native_id, role, exchange, tool_name, is_error, timestamp, text FROM messages
      WHERE session_key = ? AND exchange BETWEEN ? AND ? ${tools === "none" ? "AND role != 'tool'" : ""} ORDER BY seq`)
      .all(session.key, from, to);

    const exchanges: { index: number; messages: ReadMessageView[] }[] = [];
    for (const row of rows) {
      const index = Number(row.exchange);
      const text = String(row.text);
      const message: ReadMessageView = {
        ref: `${session.key}#${String(row.native_id)}`,
        role: String(row.role) as ReadMessageView["role"],
        ...(row.tool_name ? { toolName: String(row.tool_name) } : {}),
        ...(Number(row.is_error) === 1 ? { isError: true } : {}),
        timestamp: nullable(row.timestamp),
        text: row.role === "tool" && tools === "summary" ? text.split("\n")[0] ?? "" : text,
      };
      const current = exchanges.at(-1);
      if (current?.index === index) current.messages.push(message);
      else exchanges.push({ index, messages: [message] });
    }
    return {
      session,
      revision: session.revision,
      ...(input.revision !== undefined ? { changedSinceRevision: input.revision !== session.revision } : {}),
      exchanges,
    };
  }

  private messageByRef(ref: string): { session: SessionSummary; row: Row } {
    const hash = ref.lastIndexOf("#");
    if (hash <= 0) throw new ApiError("invalid_input", "A message ref looks like `<session key>#<message id>`.");
    const session = this.resolveSession(ref.slice(0, hash));
    const row = this.db.prepare("SELECT native_id, role, exchange, tool_name, text FROM messages WHERE session_key = ? AND native_id = ?")
      .get(session.key, ref.slice(hash + 1));
    if (!row) throw new ApiError("not_found", `No message ${ref.slice(hash + 1)} in session ${session.key}.`);
    return { session, row };
  }

  private lineage(input: OperationInput<"session_lineage">) {
    const session = this.resolveSession(input.session);
    const byKey = (key: string) => {
      const row = this.db.prepare(`SELECT ${SESSION_COLUMNS} FROM ${SESSION_FROM} WHERE s.key = ?`).get(key);
      return row ? toSummary(row) : undefined;
    };
    const ancestors: SessionSummary[] = [];
    let unresolvedParent: string | undefined;
    const seen = new Set([session.key]);
    for (let parent = session.parentKey; parent && !seen.has(parent);) {
      seen.add(parent);
      const found = byKey(parent);
      if (!found) { unresolvedParent = parent; break; }
      ancestors.unshift(found);
      parent = found.parentKey;
    }
    let budget = 100;
    const children = (key: string, depth: number): LineageNode[] => {
      if (depth > 4 || budget <= 0) return [];
      const rows = this.db.prepare(`SELECT ${SESSION_COLUMNS} FROM ${SESSION_FROM} WHERE s.parent_key = ?
        ORDER BY s.created_at, s.key LIMIT ?`).all(key, budget);
      budget -= rows.length;
      return rows.map((row) => {
        const child = toSummary(row);
        return { session: child, children: seen.has(child.key) ? [] : children(child.key, depth + 1) };
      });
    };
    return { session, ancestors, children: children(session.key, 1), ...(unresolvedParent ? { unresolvedParent } : {}) };
  }

  private bookmarkRow(where: string, ...params: (string | number)[]): Bookmark[] {
    return this.db.prepare(`SELECT b.*, s.title, m.exchange FROM bookmarks b
      LEFT JOIN sessions s ON s.key = b.session_key
      LEFT JOIN messages m ON m.session_key = b.session_key AND m.native_id = b.message_native_id
      ${where}`).all(...params).map((row) => ({
      id: Number(row.id),
      ref: `${String(row.session_key)}#${String(row.message_native_id)}`,
      sessionKey: String(row.session_key),
      sessionTitle: nullable(row.title),
      role: String(row.role) as Bookmark["role"],
      note: nullable(row.note),
      excerpt: String(row.excerpt),
      createdAt: String(row.created_at),
      exchange: row.exchange == null ? null : Number(row.exchange),
    }));
  }

  private addBookmark(input: OperationInput<"add_bookmark">) {
    let target: { session: SessionSummary; row: Row };
    if (input.ref) target = this.messageByRef(input.ref);
    else if (input.session) {
      const session = this.resolveSession(input.session);
      const row = this.db.prepare(`SELECT native_id, role, exchange, text FROM messages WHERE session_key = ?
        ORDER BY role = 'assistant' DESC, seq DESC LIMIT 1`).get(session.key);
      if (!row) throw new ApiError("not_found", `Session ${session.key} has no messages to bookmark.`);
      target = { session, row };
    } else throw new ApiError("invalid_input", "Pass a message `ref`, or a `session` to bookmark its latest reply.");
    const text = String(target.row.text).replace(/\s+/g, " ").trim();
    const excerpt = text.length > 500 ? `${text.slice(0, 499)}…` : text;
    this.db.prepare(`INSERT INTO bookmarks(session_key, message_native_id, role, note, excerpt, created_at)
      VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(session_key, message_native_id)
      DO UPDATE SET note = COALESCE(excluded.note, bookmarks.note)`).run(target.session.key, String(target.row.native_id),
      String(target.row.role), input.note?.trim() || null, excerpt, new Date().toISOString());
    const [bookmark] = this.bookmarkRow("WHERE b.session_key = ? AND b.message_native_id = ?", target.session.key, String(target.row.native_id));
    if (!bookmark) throw new ApiError("internal", "The bookmark was not saved.");
    this.options.onBookmarksChange?.([bookmark.id]);
    return bookmark;
  }

  private listBookmarks(input: OperationInput<"list_bookmarks">) {
    const limit = clamp(input.limit, LIMITS.bookmarks);
    const offset = decodeCursor(input.cursor);
    const where: string[] = [];
    const params: (string | number)[] = [];
    if (input.session) { where.push("b.session_key = ?"); params.push(this.resolveSession(input.session).key); }
    if (input.query) {
      where.push("(b.note LIKE ? OR b.excerpt LIKE ? OR s.title LIKE ?)");
      params.push(...Array(3).fill(`%${input.query}%`));
    }
    const rows = this.bookmarkRow(`${where.length ? `WHERE ${where.join(" AND ")}` : ""}
      ORDER BY b.created_at DESC, b.id DESC LIMIT ? OFFSET ?`, ...params, limit + 1, offset);
    return { bookmarks: rows.slice(0, limit), ...(rows.length > limit ? { nextCursor: encodeCursor(offset + limit) } : {}) };
  }

  private removeBookmark(input: OperationInput<"remove_bookmark">) {
    const removed = Number(this.db.prepare("DELETE FROM bookmarks WHERE id = ?").run(input.id).changes) > 0;
    if (removed) this.options.onBookmarksChange?.([input.id]);
    return { removed };
  }

  private status() {
    const sources = this.db.prepare(`SELECT s.source, COUNT(*) AS sessions, SUM(s.message_count) AS messages,
      SUM(u.missing) AS missing FROM ${SESSION_FROM} GROUP BY s.source ORDER BY s.source`).all();
    const errors = this.db.prepare("SELECT source, locator, error FROM units WHERE error IS NOT NULL LIMIT 20").all();
    return {
      version: VERSION,
      indexPath: this.options.indexPath,
      lastScanAt: this.indexer.lastScanAt ? new Date(this.indexer.lastScanAt).toISOString() : null,
      sources: sources.map((row) => ({
        source: String(row.source), sessions: Number(row.sessions), messages: Number(row.messages ?? 0), missing: Number(row.missing ?? 0),
      })),
      bookmarks: Number(this.db.prepare("SELECT COUNT(*) AS n FROM bookmarks").get()?.n ?? 0),
      errors: [
        ...(this.lastReport?.errors.filter((error) => !error.locator) ?? []),
        ...errors.map((row) => ({ source: String(row.source), locator: String(row.locator), message: String(row.error) })),
      ],
    };
  }

  private async refresh() {
    const report = await this.indexer.scan();
    this.lastReport = report;
    return { indexed: report.indexed, failed: report.failed, missing: report.missing, changed: report.changed.length };
  }
}
