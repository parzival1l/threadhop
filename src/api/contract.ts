import { Schema } from "effect";
import { ROLES, SOURCES } from "../history/model.js";

// The single contract for every client. The daemon validates requests with these
// schemas; MCP tool input schemas and the OpenAPI document are generated from them.
// Sizes are measured in characters (UTF-16 code units), not tokens.

export const LIMITS = {
  listSessions: { default: 20, max: 100 },
  search: { default: 10, max: 50 },
  bookmarks: { default: 20, max: 100 },
  readBudget: { default: 12_000, max: 200_000 },
  messageChars: { default: 4_000, max: 200_000 },
  readMessage: { default: 8_000, max: 200_000 },
} as const;

const Count = Schema.Int.pipe(Schema.positive());
const Text = (description: string) => Schema.String.annotations({ description });
const Source = Schema.Literal(...SOURCES).annotations({ description: "Agent that produced the session." });
const SessionRef = Text(
  "Session to read: a key such as `codex:0199a1b2-…`, the agent's own session ID, or a unique prefix of either (at least 4 characters).",
);
const Cursor = Text("Opaque continuation token from the previous page's `nextCursor`.");
const limit = (what: string, bounds: { default: number; max: number }) =>
  Count.annotations({ description: `Maximum ${what} to return. Default ${bounds.default}; values above ${bounds.max} are clamped.` });

export const ListSessionsInput = Schema.Struct({
  source: Schema.optional(Source),
  project: Schema.optional(Text("Only sessions whose working directory contains this text.")),
  query: Schema.optional(Text("Only sessions whose title or key contains this text.")),
  parent: Schema.optional(Text("Only direct children (subagents, forks) of this session.")),
  includeChildren: Schema.optional(Schema.Boolean.annotations({
    description: "Include subagent and fork sessions in the list. Default false: only top-level sessions are listed.",
  })),
  limit: Schema.optional(limit("sessions", LIMITS.listSessions)),
  cursor: Schema.optional(Cursor),
});

export const SearchInput = Schema.Struct({
  query: Text("Words to find (all must match; each word also matches as a prefix). Put a phrase in double quotes."),
  source: Schema.optional(Source),
  project: Schema.optional(Text("Only sessions whose working directory contains this text.")),
  session: Schema.optional(SessionRef),
  roles: Schema.optional(Schema.Array(Schema.Literal(...ROLES)).annotations({
    description: "Message roles to search. Default [\"user\", \"assistant\"]; add \"tool\" to search tool calls and their output.",
  })),
  limit: Schema.optional(limit("hits", LIMITS.search)),
  cursor: Schema.optional(Cursor),
});

export const ReadSessionInput = Schema.Struct({
  session: SessionRef,
  last: Schema.optional(Count.annotations({
    description: "Read at most this many of the latest exchanges. Without `from`, the read always keeps the original request and fills the rest of the budget with the newest exchanges.",
  })),
  from: Schema.optional(Count.annotations({ description: "First exchange to read (1-based). Use with `to`, or alone to page forward." })),
  to: Schema.optional(Count.annotations({ description: "Last exchange to read, inclusive." })),
  budget: Schema.optional(Count.annotations({
    description: `Response budget in characters. Default ${LIMITS.readBudget.default}; maximum ${LIMITS.readBudget.max}.`,
  })),
  messageChars: Schema.optional(Count.annotations({
    description: `Longest text shown for one message before it is cut; fetch the rest with read_message. Default ${LIMITS.messageChars.default}.`,
  })),
  tools: Schema.optional(Schema.Literal("summary", "full", "none").annotations({
    description: "How to show tool calls: one summary line each (default), the stored excerpt of their output, or not at all.",
  })),
  revision: Schema.optional(Schema.Int.annotations({
    description: "Revision from an earlier read. The response says whether the session changed since then.",
  })),
});

export const ReadMessageInput = Schema.Struct({
  ref: Text("Message reference from a read or search result, such as `claude:5f0c…#a1b2`."),
  offset: Schema.optional(Schema.NonNegativeInt.annotations({ description: "Character offset to start from. Default 0." })),
  length: Schema.optional(Count.annotations({
    description: `Characters to return. Default ${LIMITS.readMessage.default}; maximum ${LIMITS.readMessage.max}.`,
  })),
});

export const LineageInput = Schema.Struct({ session: SessionRef });

export const AddBookmarkInput = Schema.Struct({
  ref: Schema.optional(Text("Message to bookmark. Omit it and pass `session` to bookmark that session's latest reply.")),
  session: Schema.optional(SessionRef),
  note: Schema.optional(Text("Why this message matters, in the person's words.")),
});

export const ListBookmarksInput = Schema.Struct({
  query: Schema.optional(Text("Only bookmarks whose note, excerpt, or session title contains this text.")),
  session: Schema.optional(SessionRef),
  limit: Schema.optional(limit("bookmarks", LIMITS.bookmarks)),
  cursor: Schema.optional(Cursor),
});

export const RemoveBookmarkInput = Schema.Struct({ id: Count.annotations({ description: "Bookmark ID." }) });
export const EmptyInput = Schema.Struct({});

/** Every operation. `mcp` marks the ones exposed to agents as tools. */
export const OPERATIONS = {
  list_sessions: {
    input: ListSessionsInput,
    mcp: true,
    summary: "List indexed sessions from every agent (Claude Code, Codex, OpenCode, Pi), newest first. Returns session keys to pass to read_session.",
  },
  search: {
    input: SearchInput,
    mcp: true,
    summary: "Full-text search across all indexed sessions. Each hit has a message ref, its session key, and its exchange number for a follow-up read_session or read_message.",
  },
  read_session: {
    input: ReadSessionInput,
    mcp: true,
    summary: "Read a session's cleaned exchanges (a human prompt and everything until the next one) within a character budget. By default returns the original request plus the latest exchanges and lists what it skipped, so you can fetch more with `from`/`to`.",
  },
  read_message: {
    input: ReadMessageInput,
    mcp: true,
    summary: "Read one message's full text in pages, for messages that read_session cut short.",
  },
  session_lineage: {
    input: LineageInput,
    mcp: true,
    summary: "Show a session's parents and its subagent and fork sessions.",
  },
  add_bookmark: {
    input: AddBookmarkInput,
    mcp: true,
    summary: "Bookmark a message so it can be recalled later, with an optional note. Bookmarks are a human signal: add one when the person asks you to remember or mark something.",
  },
  list_bookmarks: {
    input: ListBookmarksInput,
    mcp: true,
    summary: "Recall bookmarked messages, newest first, optionally filtered by text or session.",
  },
  remove_bookmark: { input: RemoveBookmarkInput, mcp: true, summary: "Delete a bookmark by ID." },
  status: { input: EmptyInput, mcp: false, summary: "Index location, per-source counts, and the last scan's errors." },
  refresh: { input: EmptyInput, mcp: false, summary: "Scan every source now and index what changed." },
} as const;

export type OperationName = keyof typeof OPERATIONS;
export type OperationInput<N extends OperationName> = Schema.Schema.Type<(typeof OPERATIONS)[N]["input"]>;

// ---- Responses (plain JSON) ----

export interface SessionSummary {
  readonly key: string;
  readonly source: (typeof SOURCES)[number];
  readonly nativeId: string;
  readonly title: string | null;
  readonly project: string | null;
  readonly createdAt: string | null;
  readonly updatedAt: string | null;
  readonly parentKey: string | null;
  readonly relation: "subagent" | "fork" | null;
  readonly messageCount: number;
  readonly exchangeCount: number;
  readonly childCount: number;
  readonly revision: number;
  /** The source file or row is gone; the indexed copy remains readable. */
  readonly missing: boolean;
}

export interface ListSessionsResult {
  readonly sessions: readonly SessionSummary[];
  readonly nextCursor?: string;
}

export interface SearchHit {
  readonly ref: string;
  readonly session: Pick<SessionSummary, "key" | "source" | "title" | "project">;
  readonly exchange: number;
  readonly role: (typeof ROLES)[number];
  readonly toolName: string | null;
  readonly timestamp: string | null;
  /** Matched words are wrapped in [square brackets]. */
  readonly snippet: string;
}

export interface SearchResult {
  readonly hits: readonly SearchHit[];
  readonly nextCursor?: string;
}

export interface ReadMessageView {
  readonly ref: string;
  readonly role: (typeof ROLES)[number];
  readonly toolName?: string;
  readonly isError?: boolean;
  readonly timestamp: string | null;
  readonly text: string;
  /** Present when `text` was cut; continue with read_message from `nextOffset`. */
  readonly truncated?: { readonly totalChars: number; readonly nextOffset: number };
}

export interface ExchangeView {
  readonly index: number;
  readonly messages: readonly ReadMessageView[];
  /**
   * Messages left out to fit the budget. The prompt and the latest replies are kept
   * first and tool calls are dropped first; read this exchange with a larger budget to see them.
   */
  readonly hiddenMessages?: number;
}

export interface ReadSessionResult {
  readonly session: SessionSummary;
  readonly revision: number;
  /** True when the request's `revision` no longer matches. */
  readonly changedSinceRevision?: boolean;
  readonly exchanges: readonly ExchangeView[];
  readonly omitted: {
    readonly count: number;
    readonly ranges: readonly { readonly from: number; readonly to: number }[];
    readonly previews: readonly { readonly index: number; readonly prompt: string }[];
  };
  readonly next?: { readonly from: number };
  readonly budget: { readonly unit: "characters"; readonly limit: number; readonly used: number };
}

export interface ReadMessageResult {
  readonly ref: string;
  readonly sessionKey: string;
  readonly exchange: number;
  readonly role: (typeof ROLES)[number];
  readonly totalChars: number;
  readonly offset: number;
  readonly text: string;
  readonly nextOffset?: number;
}

export interface LineageNode {
  readonly session: SessionSummary;
  readonly children: readonly LineageNode[];
}

export interface LineageResult {
  readonly session: SessionSummary;
  /** Root first. */
  readonly ancestors: readonly SessionSummary[];
  readonly children: readonly LineageNode[];
  /** Parent key recorded by the source when that session is not indexed. */
  readonly unresolvedParent?: string;
}

export interface Bookmark {
  readonly id: number;
  readonly ref: string;
  readonly sessionKey: string;
  readonly sessionTitle: string | null;
  readonly role: (typeof ROLES)[number];
  readonly note: string | null;
  readonly excerpt: string;
  readonly createdAt: string;
  /** Null when the message is no longer in the index. */
  readonly exchange: number | null;
}

export interface ListBookmarksResult {
  readonly bookmarks: readonly Bookmark[];
  readonly nextCursor?: string;
}

export interface StatusResult {
  readonly version: string;
  readonly indexPath: string;
  readonly lastScanAt: string | null;
  readonly sources: readonly { readonly source: string; readonly sessions: number; readonly messages: number; readonly missing: number }[];
  readonly bookmarks: number;
  readonly errors: readonly { readonly source: string; readonly locator?: string; readonly message: string }[];
}

export interface OperationResults {
  list_sessions: ListSessionsResult;
  search: SearchResult;
  read_session: ReadSessionResult;
  read_message: ReadMessageResult;
  session_lineage: LineageResult;
  add_bookmark: Bookmark;
  list_bookmarks: ListBookmarksResult;
  remove_bookmark: { readonly removed: boolean };
  status: StatusResult;
  refresh: { readonly indexed: number; readonly failed: number; readonly missing: number; readonly changed: number };
}

export type ErrorCode = "invalid_input" | "not_found" | "ambiguous" | "unauthorized" | "internal";

export class ApiError extends Error {
  constructor(readonly code: ErrorCode, message: string) {
    super(message);
  }
}

export const VERSION = "0.1.0";
