// The normalized exchange model every transcript source is mapped into.
// Adapters keep native identifiers so references stay stable across reindexing;
// they never rewrite the source files or databases they read.

export const SOURCES = ["claude", "codex", "opencode", "pi"] as const;
export type SourceName = (typeof SOURCES)[number];

export const ROLES = ["user", "assistant", "tool"] as const;
export type Role = (typeof ROLES)[number];

export const RELATIONS = ["subagent", "fork"] as const;
export type Relation = (typeof RELATIONS)[number];

export interface NormalizedMessage {
  /** Stable within its session: a native record/message/part ID, or a line marker when the source has none. */
  readonly nativeId: string;
  /** `user` is a human prompt. `tool` is one tool call with a short summary of its input and outcome. */
  readonly role: Role;
  readonly text: string;
  readonly timestamp?: string | undefined;
  readonly toolName?: string | undefined;
  readonly isError?: boolean | undefined;
}

export interface NormalizedSession {
  readonly source: SourceName;
  /** The source's own session/thread ID. */
  readonly nativeId: string;
  /** Working directory the agent ran in, when the source records one. */
  readonly project?: string | undefined;
  readonly title?: string | undefined;
  readonly createdAt?: string | undefined;
  readonly updatedAt?: string | undefined;
  /** Parent session key (`source:nativeId`) for subagents and forks. */
  readonly parentKey?: string | undefined;
  readonly relation?: Relation | undefined;
  /** Messages on the session's current conversation path, in order. */
  readonly messages: readonly NormalizedMessage[];
}

/** One independently re-indexable thing on disk: a file, or one session inside a database. */
export interface SourceUnit {
  readonly source: SourceName;
  /** Unique across all sources, such as an absolute file path or `<db path>#<session id>`. */
  readonly locator: string;
  /** Changes whenever the unit's content may have changed (size+mtime, or an updated-at column). */
  readonly fingerprint: string;
}

export interface SourceAdapter {
  readonly name: SourceName;
  /** Lists units cheaply (stat calls or one metadata query). Missing roots yield no units. */
  discover(): Promise<readonly SourceUnit[]>;
  /** Reads one unit. A unit may yield no sessions (for example, an empty transcript). */
  load(unit: SourceUnit): Promise<readonly NormalizedSession[]>;
}

export const sessionKey = (source: SourceName, nativeId: string) => `${source}:${nativeId}`;

/** Keeps the first line of a long value readable in one-line tool summaries. */
export function clip(text: string, max: number): string {
  const flat = text.replace(/\s+/g, " ").trim();
  return flat.length <= max ? flat : `${flat.slice(0, max - 1)}…`;
}

/** Builds a tool message body: one summary line, then a bounded excerpt of its output. */
export function toolText(name: string, input: string, output: string | undefined, isError = false): string {
  const head = `${name}${input ? `: ${clip(input, 200)}` : ""}${isError ? " (failed)" : ""}`;
  const body = output?.trim();
  if (!body) return head;
  return `${head}\n${body.length > 2000 ? `${body.slice(0, 2000)}\n… [${body.length - 2000} more characters of output]` : body}`;
}

/** Renders unknown tool input (an object or JSON string) as a compact single line. */
export function describeInput(input: unknown): string {
  let value: unknown = input;
  if (typeof input === "string") {
    try {
      value = JSON.parse(input);
    } catch {
      return input;
    }
  }
  if (value && typeof value === "object" && !Array.isArray(value)) {
    const record = value as Record<string, unknown>;
    for (const key of ["command", "cmd", "file_path", "filePath", "path", "pattern", "query", "url", "description", "prompt"]) {
      const field = record[key];
      if (typeof field === "string" && field) return field;
      if (Array.isArray(field) && field.every((part): part is string => typeof part === "string")) return field.join(" ");
    }
    return JSON.stringify(value);
  }
  return value === undefined ? "" : JSON.stringify(value);
}

/** Flattens tool output that may be a string, a content-block array, or an object. */
export function describeOutput(output: unknown): string {
  if (output == null) return "";
  if (typeof output === "string") return output;
  if (Array.isArray(output)) {
    return output.map((part) => {
      if (typeof part === "string") return part;
      if (part && typeof part === "object" && typeof (part as { text?: unknown }).text === "string") {
        return (part as { text: string }).text;
      }
      if (part && typeof part === "object" && (part as { type?: unknown }).type === "image") return "[image]";
      return "";
    }).filter(Boolean).join("\n");
  }
  if (typeof output === "object") {
    const record = output as Record<string, unknown>;
    for (const key of ["output", "stdout", "content", "text", "result"]) {
      if (record[key] != null) return describeOutput(record[key]);
    }
    return JSON.stringify(output);
  }
  return String(output);
}
