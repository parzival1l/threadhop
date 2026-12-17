import { open, readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { basename, join } from "node:path";
import {
  describeInput, describeOutput, type NormalizedMessage, type NormalizedSession, type SourceAdapter, sessionKey,
  toolText,
} from "../history/model.js";
import { firstPrompt } from "./claude.js";
import { arr, fileUnits, obj, parseJsonl, str, walkFiles } from "./files.js";

// Pi writes <agent dir>/sessions/--<encoded cwd>--/<timestamp>_<id>.jsonl: a session
// header, then entries linked by parentId into a tree. Pi treats the last entry as
// the leaf, so the current branch is the parent walk from the last line.
export function piAdapter(
  sessionsDir = process.env.PI_CODING_AGENT_SESSION_DIR
    ?? join(process.env.PI_CODING_AGENT_DIR ?? join(homedir(), ".pi", "agent"), "sessions"),
): SourceAdapter {
  return {
    name: "pi",
    async discover() {
      return fileUnits("pi", await walkFiles(sessionsDir, (path) => path.endsWith(".jsonl"), 1));
    },
    async load(unit) {
      const text = await readFile(unit.locator, "utf8");
      const parentPath = str(parseJsonl(text.slice(0, text.indexOf("\n") + 1 || undefined))[0]?.value.parentSession);
      const parentId = parentPath ? await readPiSessionId(parentPath) : undefined;
      const session = parsePiSession(text, parentId);
      return session ? [session] : [];
    },
  };
}

/** Reads a session file's ID from its header, falling back to the `<timestamp>_<id>.jsonl` name. */
async function readPiSessionId(path: string): Promise<string | undefined> {
  try {
    const handle = await open(path, "r");
    try {
      const buffer = Buffer.alloc(4096);
      const { bytesRead } = await handle.read(buffer, 0, buffer.length, 0);
      const firstLine = buffer.subarray(0, bytesRead).toString("utf8").split("\n")[0] ?? "";
      const id = str(parseJsonl(firstLine)[0]?.value.id);
      if (id) return id;
    } finally {
      await handle.close();
    }
  } catch {
    // The parent file may have been deleted; the name still carries its ID.
  }
  return basename(path, ".jsonl").split("_").at(-1) || undefined;
}

interface Entry {
  readonly id: string;
  readonly parentId: string | null;
  readonly value: Record<string, unknown>;
}

export function parsePiSession(text: string, parentId?: string): NormalizedSession | undefined {
  const records = parseJsonl(text);
  const header = records[0]?.value;
  if (header?.type !== "session") return undefined;
  const nativeId = str(header.id);
  if (!nativeId) return undefined;

  // Version 1 files have no entry IDs and form a list; give them the same shape Pi's migration would.
  const entries = new Map<string, Entry>();
  let leaf: Entry | undefined;
  let title: string | undefined;
  for (const { line, value } of records.slice(1)) {
    const id = str(value.id) ?? `L${line}`;
    const entry: Entry = {
      id,
      parentId: value.id === undefined ? leaf?.id ?? null : str(value.parentId) ?? null,
      value,
    };
    entries.set(id, entry);
    leaf = entry;
    // The latest name wins, and an empty name clears it.
    if (value.type === "session_info") title = typeof value.name === "string" ? value.name.trim() || undefined : undefined;
  }

  const branch: Entry[] = [];
  for (let entry = leaf, guard = 0; entry && guard <= entries.size; guard++) {
    branch.push(entry);
    entry = entry.parentId ? entries.get(entry.parentId) : undefined;
  }
  branch.reverse();

  const messages: NormalizedMessage[] = [];
  const tools = new Map<string, { at: number; input: string }>();
  for (const { id, value } of branch) {
    if (value.type !== "message") continue;
    const message = obj(value.message);
    if (!message) continue;
    const timestamp = str(value.timestamp);
    const content = typeof message.content === "string"
      ? [{ type: "text", text: message.content }]
      : arr(message.content).map(obj).filter((block) => block !== undefined);
    const prose = content.filter((block) => block.type === "text").map((block) => str(block.text) ?? "").join("\n\n").trim();

    switch (message.role) {
      case "user": {
        const shown = prose || (content.some((block) => block.type === "image") ? "[User attachment; content omitted]" : "");
        if (shown) messages.push({ nativeId: id, role: "user", text: shown, timestamp });
        break;
      }
      case "assistant": {
        if (prose) messages.push({ nativeId: id, role: "assistant", text: prose, timestamp });
        for (const call of content.filter((block) => block.type === "toolCall")) {
          const callId = str(call.id) ?? `${id}:${tools.size}`;
          const name = str(call.name) ?? "tool";
          const input = describeInput(call.arguments);
          tools.set(callId, { at: messages.length, input });
          messages.push({ nativeId: callId, role: "tool", toolName: name, text: toolText(name, input, undefined), timestamp });
        }
        break;
      }
      case "toolResult": {
        const call = tools.get(str(message.toolCallId) ?? "");
        const existing = call && messages[call.at];
        if (!call || !existing) break;
        const isError = message.isError === true;
        messages[call.at] = {
          ...existing, isError, text: toolText(existing.toolName ?? "tool", call.input, describeOutput(content), isError),
        };
        break;
      }
      case "bashExecution": {
        const exit = typeof message.exitCode === "number" ? message.exitCode : undefined;
        const isError = exit !== undefined && exit !== 0;
        messages.push({
          nativeId: id, role: "tool", toolName: "bash", isError, timestamp,
          text: toolText("bash", str(message.command) ?? "", str(message.output), isError),
        });
        break;
      }
      default:
        break;
    }
  }
  if (messages.length === 0) return undefined;
  const lastStamp = branch.at(-1)?.value.timestamp;
  return {
    source: "pi",
    nativeId,
    project: str(header.cwd),
    title: title ?? firstPrompt(messages),
    createdAt: str(header.timestamp),
    updatedAt: str(lastStamp) ?? str(header.timestamp),
    messages,
    ...(parentId ? { parentKey: sessionKey("pi", parentId), relation: "fork" as const } : {}),
  };
}
