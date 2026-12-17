import { Schema } from "effect";
import { RELATIONS, ROLES, SOURCES } from "../history/model.js";

// The single contract for every client. The daemon validates requests with these
// schemas; MCP tool input schemas and the OpenAPI document are generated from them.
// Lists are paged; reads return exactly the exchanges asked for, so each agent
// decides how much of a session to pull into its context.

export const LIMITS = {
  listSessions: { default: 20, max: 100 },
  search: { default: 10, max: 50 },
  bookmarks: { default: 20, max: 100 },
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
    description: "Read only the latest N exchanges. Cannot be combined with `from`/`to`.",
  })),
  from: Schema.optional(Count.annotations({ description: "First exchange to read (1-based)." })),
  to: Schema.optional(Count.annotations({ description: "Last exchange to read, inclusive." })),
  tools: Schema.optional(Schema.Literal("summary", "full", "none").annotations({
    description: "How to show tool calls: one summary line each (default), the stored excerpt of their output, or not at all.",
  })),
  revision: Schema.optional(Schema.Int.annotations({
    description: "Revision from an earlier read. The response says whether the session changed since then.",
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

// ---- Responses ----
// Plain JSON values. Types are derived from these schemas, which also describe
// responses in the OpenAPI document and the MCP tools' output schemas.

const Nullable = (schema: Schema.Schema<string>) => Schema.NullOr(schema);
const Role = Schema.Literal(...ROLES);
const NextCursor = Schema.optional(Schema.String.annotations({ description: "Pass as `cursor` to get the next page." }));

export const SessionSummary = Schema.Struct({
  key: Schema.String,
  source: Source,
  nativeId: Schema.String,
  title: Nullable(Schema.String),
  project: Nullable(Schema.String),
  createdAt: Nullable(Schema.String),
  updatedAt: Nullable(Schema.String),
  parentKey: Nullable(Schema.String),
  relation: Schema.NullOr(Schema.Literal(...RELATIONS)),
  messageCount: Schema.Int,
  exchangeCount: Schema.Int,
  childCount: Schema.Int,
  revision: Schema.Int,
  missing: Schema.Boolean.annotations({ description: "The source file or row is gone; the indexed copy remains readable." }),
}).annotations({ identifier: "SessionSummary" });
export type SessionSummary = typeof SessionSummary.Type;

export const ListSessionsResult = Schema.Struct({ sessions: Schema.Array(SessionSummary), nextCursor: NextCursor });
export type ListSessionsResult = typeof ListSessionsResult.Type;

export const SearchHit = Schema.Struct({
  ref: Schema.String,
  session: SessionSummary.pick("key", "source", "title", "project"),
  exchange: Schema.Int,
  role: Role,
  toolName: Nullable(Schema.String),
  timestamp: Nullable(Schema.String),
  snippet: Schema.String.annotations({ description: "Matched words are wrapped in [square brackets]." }),
});
export type SearchHit = typeof SearchHit.Type;

export const SearchResult = Schema.Struct({ hits: Schema.Array(SearchHit), nextCursor: NextCursor });
export type SearchResult = typeof SearchResult.Type;

export const ReadMessageView = Schema.Struct({
  ref: Schema.String,
  role: Role,
  toolName: Schema.optional(Schema.String),
  isError: Schema.optional(Schema.Boolean),
  timestamp: Nullable(Schema.String),
  text: Schema.String,
});
export type ReadMessageView = typeof ReadMessageView.Type;

export const ExchangeView = Schema.Struct({ index: Schema.Int, messages: Schema.Array(ReadMessageView) });
export type ExchangeView = typeof ExchangeView.Type;

export const ReadSessionResult = Schema.Struct({
  session: SessionSummary,
  revision: Schema.Int,
  changedSinceRevision: Schema.optional(Schema.Boolean.annotations({ description: "True when the request's `revision` no longer matches." })),
  exchanges: Schema.Array(ExchangeView),
});
export type ReadSessionResult = typeof ReadSessionResult.Type;

export interface LineageNode {
  readonly session: SessionSummary;
  readonly children: readonly LineageNode[];
}
export const LineageNode: Schema.Schema<LineageNode> = Schema.Struct({
  session: SessionSummary,
  children: Schema.Array(Schema.suspend((): Schema.Schema<LineageNode> => LineageNode)),
}).annotations({ identifier: "LineageNode" });

export const LineageResult = Schema.Struct({
  session: SessionSummary,
  ancestors: Schema.Array(SessionSummary).annotations({ description: "Root first." }),
  children: Schema.Array(LineageNode),
  unresolvedParent: Schema.optional(Schema.String.annotations({ description: "Parent key recorded by the source when that session is not indexed." })),
});
export type LineageResult = typeof LineageResult.Type;

export const Bookmark = Schema.Struct({
  id: Schema.Int,
  ref: Schema.String,
  sessionKey: Schema.String,
  sessionTitle: Nullable(Schema.String),
  role: Role,
  note: Nullable(Schema.String),
  excerpt: Schema.String,
  createdAt: Schema.String,
  exchange: Schema.NullOr(Schema.Int).annotations({ description: "Null when the message is no longer in the index." }),
}).annotations({ identifier: "Bookmark" });
export type Bookmark = typeof Bookmark.Type;

export const ListBookmarksResult = Schema.Struct({ bookmarks: Schema.Array(Bookmark), nextCursor: NextCursor });
export type ListBookmarksResult = typeof ListBookmarksResult.Type;

const ScanError = Schema.Struct({ source: Schema.String, locator: Schema.optional(Schema.String), message: Schema.String });

export const StatusResult = Schema.Struct({
  version: Schema.String,
  indexPath: Schema.String,
  lastScanAt: Nullable(Schema.String),
  sources: Schema.Array(Schema.Struct({ source: Schema.String, sessions: Schema.Int, messages: Schema.Int, missing: Schema.Int })),
  bookmarks: Schema.Int,
  errors: Schema.Array(ScanError),
});
export type StatusResult = typeof StatusResult.Type;

export const RemoveBookmarkResult = Schema.Struct({ removed: Schema.Boolean });
export const RefreshResult = Schema.Struct({ indexed: Schema.Int, failed: Schema.Int, missing: Schema.Int, changed: Schema.Int });

/** Every operation. `mcp` marks the ones exposed to agents as tools. */
export const OPERATIONS = {
  list_sessions: {
    input: ListSessionsInput, output: ListSessionsResult,
    mcp: true,
    summary: "List indexed sessions from every agent (Claude Code, Codex, OpenCode, Pi), newest first. Returns session keys to pass to read_session.",
  },
  search: {
    input: SearchInput, output: SearchResult,
    mcp: true,
    summary: "Full-text search across all indexed sessions. Each hit has a message ref, its session key, and its exchange number for a follow-up read_session.",
  },
  read_session: {
    input: ReadSessionInput, output: ReadSessionResult,
    mcp: true,
    summary: "Read a session's cleaned exchanges (a human prompt and everything until the next one). Returns the whole session unless you pass `last` or `from`/`to`; check the session's exchangeCount from list_sessions or search to choose a range.",
  },
  session_lineage: {
    input: LineageInput, output: LineageResult,
    mcp: true,
    summary: "Show a session's parents and its subagent and fork sessions.",
  },
  add_bookmark: {
    input: AddBookmarkInput, output: Bookmark,
    mcp: true,
    summary: "Bookmark a message so it can be recalled later, with an optional note. Bookmarks are a human signal: add one when the person asks you to remember or mark something.",
  },
  list_bookmarks: {
    input: ListBookmarksInput, output: ListBookmarksResult,
    mcp: true,
    summary: "Recall bookmarked messages, newest first, optionally filtered by text or session.",
  },
  remove_bookmark: { input: RemoveBookmarkInput, output: RemoveBookmarkResult, mcp: true, summary: "Delete a bookmark by ID." },
  status: { input: EmptyInput, output: StatusResult, mcp: false, summary: "Index location, per-source counts, and the last scan's errors." },
  refresh: { input: EmptyInput, output: RefreshResult, mcp: false, summary: "Scan every source now and index what changed." },
} as const;

export type OperationName = keyof typeof OPERATIONS;
export type OperationInput<N extends OperationName> = Schema.Schema.Type<(typeof OPERATIONS)[N]["input"]>;
export type OperationResults = { [N in OperationName]: Schema.Schema.Type<(typeof OPERATIONS)[N]["output"]> };

export type ErrorCode = "invalid_input" | "not_found" | "ambiguous" | "unauthorized" | "internal";

export class ApiError extends Error {
  constructor(readonly code: ErrorCode, message: string) {
    super(message);
  }
}

export const VERSION = "0.1.0";
