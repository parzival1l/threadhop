import type { DatabaseSync } from "node:sqlite";
import { Either, ParseResult, Schema } from "effect";
import type { Indexer, ScanReport } from "../index/indexer.js";
import {
  ApiError, type Bookmark, type ExchangeView, LIMITS, type LineageNode, OPERATIONS, type OperationInput,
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
const MESSAGE_OVERHEAD = 24; // Approximate characters a rendered message adds beyond its text (role label, ref).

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
}

export class HistoryService {
  private lastReport: ScanReport | undefined;
  readonly handlers: Handlers;

  constructor(private readonly db: DatabaseSync, private readonly indexer: Indexer, private readonly options: ServiceOptions) {
    this.handlers = {
      list_sessions: (input) => this.listSessions(input),
      search: (input) => this.search(input),
      read_session: (input) => this.readSession(input),
      read_message: (input) => this.readMessage(input),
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
    const budget = clamp(input.budget, LIMITS.readBudget);
    const messageChars = Math.min(clamp(input.messageChars, LIMITS.messageChars), budget);
    const tools = input.tools ?? "summary";
    const rows = this.db.prepare(`SELECT native_id, role, exchange, tool_name, is_error, timestamp, text FROM messages
      WHERE session_key = ? ${tools === "none" ? "AND role != 'tool'" : ""} ORDER BY seq`).all(session.key);

    const byExchange = new Map<number, Row[]>();
    for (const row of rows) {
      const index = Number(row.exchange);
      byExchange.set(index, [...(byExchange.get(index) ?? []), row]);
    }
    const indexes = [...byExchange.keys()].sort((a, b) => a - b);
    const view = (row: Row, cap: number): ReadMessageView => {
      let full = String(row.text);
      if (row.role === "tool" && tools === "summary") full = full.split("\n")[0] ?? "";
      const text = full.length > cap ? full.slice(0, cap) : full;
      return {
        ref: `${session.key}#${String(row.native_id)}`,
        role: String(row.role) as ReadMessageView["role"],
        ...(row.tool_name ? { toolName: String(row.tool_name) } : {}),
        ...(Number(row.is_error) === 1 ? { isError: true } : {}),
        timestamp: nullable(row.timestamp),
        text,
        ...(full.length > cap ? { truncated: { totalChars: String(row.text).length, nextOffset: cap } } : {}),
      };
    };
    const cost = (message: ReadMessageView) => message.text.length + MESSAGE_OVERHEAD;
    let used = 0;
    const RANK = { user: 0, assistant: 1, tool: 2 } as const;
    /**
     * Adds an exchange within `room`. When it does not fit whole, keeps the prompt, then the
     * latest replies, then the latest tool calls, in their original order. Returns undefined
     * when nothing fits, unless `force` allows shortening the prompt to fit.
     */
    const take = (index: number, room: number, force: boolean): ExchangeView | undefined => {
      const source = byExchange.get(index) ?? [];
      const views = source.map((row) => view(row, messageChars));
      const total = views.reduce((sum, message) => sum + cost(message), 0);
      if (total <= room) {
        used += total;
        return { index, messages: views };
      }
      const order = views.map((_, position) => position)
        .sort((a, b) => RANK[views[a]!.role] - RANK[views[b]!.role] || b - a);
      const chosen = new Set<number>();
      let spent = 0;
      for (const position of order) {
        const size = cost(views[position]!);
        if (spent + size <= room) { chosen.add(position); spent += size; }
      }
      let messages = [...chosen].sort((a, b) => a - b).map((position) => views[position]!);
      if (messages.length === 0) {
        const left = room - MESSAGE_OVERHEAD;
        if (!force || left < 200 || !source[0]) return undefined;
        messages = [view(source[0], left)];
        spent = cost(messages[0]!);
      }
      used += spent;
      return { index, messages, hiddenMessages: source.length - messages.length };
    };

    const exchanges: ExchangeView[] = [];
    let next: { from: number } | undefined;
    const ranged = input.from !== undefined || input.to !== undefined;
    if (ranged) {
      const from = input.from ?? 1;
      const to = input.to ?? Number.MAX_SAFE_INTEGER;
      if (from > to) throw new ApiError("invalid_input", "`from` must not be greater than `to`.");
      for (const index of indexes.filter((i) => i >= from && i <= to)) {
        const exchange = take(index, budget - used, exchanges.length === 0);
        if (!exchange) { next = { from: index }; break; }
        exchanges.push(exchange);
        if (exchange.hiddenMessages) { next = { from: index + 1 }; break; }
      }
    } else {
      // Budgeted handoff: everything if it fits; otherwise the original request
      // plus the newest exchanges that fit, with a list of what was skipped.
      const candidates = input.last !== undefined ? indexes.slice(-input.last) : indexes;
      const exchangeCost = (index: number) =>
        (byExchange.get(index) ?? []).reduce((sum, row) => sum + cost(view(row, messageChars)), 0);
      if (candidates.reduce((sum, index) => sum + exchangeCost(index), 0) <= budget) {
        for (const index of candidates) {
          const exchange = take(index, budget - used, true);
          if (exchange) exchanges.push(exchange);
        }
      } else {
        const reserve = Math.min(1500, Math.floor(budget / 8)); // room for the list of skipped exchanges
        const first = indexes.find((index) => index >= 1);
        const prompt = first === undefined ? undefined : byExchange.get(first)?.find((row) => row.role === "user");
        const pinned: ExchangeView[] = [];
        if (first !== undefined && prompt && first !== candidates.at(-1)) {
          const message = view(prompt, Math.min(messageChars, 2000));
          used += cost(message);
          pinned.push({ index: first, messages: [message], hiddenMessages: (byExchange.get(first)?.length ?? 1) - 1 });
        }
        const tail: ExchangeView[] = [];
        for (const index of [...candidates].reverse()) {
          if (pinned.length > 0 && index <= (first ?? 0)) break;
          const exchange = take(index, budget - used - reserve, tail.length === 0);
          if (!exchange) break;
          tail.unshift(exchange);
          if (exchange.hiddenMessages) break;
        }
        exchanges.push(...pinned, ...tail);
      }
    }

    const included = new Set(exchanges.map((exchange) => exchange.index));
    const inScope = ranged ? indexes.filter((index) => index >= (input.from ?? 1) && index <= (input.to ?? Infinity)) : indexes;
    const omittedIndexes = inScope.filter((index) => !included.has(index));
    const ranges: { from: number; to: number }[] = [];
    for (const index of omittedIndexes) {
      const last = ranges.at(-1);
      if (last && last.to === index - 1) last.to = index;
      else ranges.push({ from: index, to: index });
    }
    const previewRows = omittedIndexes.length <= 20 ? omittedIndexes : [...omittedIndexes.slice(0, 10), ...omittedIndexes.slice(-10)];
    const previews = previewRows.flatMap((index) => {
      const prompt = byExchange.get(index)?.find((row) => row.role === "user");
      if (!prompt) return [];
      const line = String(prompt.text).replace(/\s+/g, " ").trim();
      return [{ index, prompt: line.length > 120 ? `${line.slice(0, 119)}…` : line }];
    });
    used += previews.reduce((sum, preview) => sum + preview.prompt.length + 12, 0);

    return {
      session,
      revision: session.revision,
      ...(input.revision !== undefined ? { changedSinceRevision: input.revision !== session.revision } : {}),
      exchanges,
      omitted: { count: omittedIndexes.length, ranges, previews },
      ...(next ? { next } : {}),
      budget: { unit: "characters" as const, limit: budget, used },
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

  private readMessage(input: OperationInput<"read_message">) {
    const { session, row } = this.messageByRef(input.ref);
    const text = String(row.text);
    const offset = input.offset ?? 0;
    const length = clamp(input.length, LIMITS.readMessage);
    const end = Math.min(text.length, offset + length);
    return {
      ref: `${session.key}#${String(row.native_id)}`,
      sessionKey: session.key,
      exchange: Number(row.exchange),
      role: String(row.role) as ReadMessageView["role"],
      totalChars: text.length,
      offset,
      text: text.slice(offset, end),
      ...(end < text.length ? { nextOffset: end } : {}),
    };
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
    const result = this.db.prepare("DELETE FROM bookmarks WHERE id = ?").run(input.id);
    return { removed: Number(result.changes) > 0 };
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
