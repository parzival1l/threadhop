import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { basename, dirname, join, sep } from "node:path";
import { cleanText } from "../claude-transcript.js";
import {
  describeInput, describeOutput, type NormalizedMessage, type NormalizedSession, type SourceAdapter, sessionKey,
  toolText,
} from "../history/model.js";
import { arr, fileUnits, obj, parseJsonl, str, walkFiles } from "./files.js";

// Claude Code stores one JSONL file per session under projects/<project slug>/,
// and each subagent's transcript under <session id>/subagents/agent-<id>.jsonl.
export function claudeAdapter(root = process.env.CLAUDE_CONFIG_DIR ?? join(homedir(), ".claude")): SourceAdapter {
  const projects = join(root, "projects");
  return {
    name: "claude",
    async discover() {
      return fileUnits("claude", await walkFiles(projects, (path) => path.endsWith(".jsonl"), 4));
    },
    async load(unit) {
      const session = parseClaudeSession(await readFile(unit.locator, "utf8"), unit.locator);
      return session ? [session] : [];
    },
  };
}

export function parseClaudeSession(text: string, path: string): NormalizedSession | undefined {
  const subagentDir = `${sep}subagents${sep}`;
  const isSubagent = path.includes(subagentDir);
  const messages: NormalizedMessage[] = [];
  const toolIndex = new Map<string, { at: number; input: string }>();
  const seen = new Set<string>();
  let nativeSessionId: string | undefined;
  let agentId: string | undefined;
  let project: string | undefined;
  let createdAt: string | undefined;
  let updatedAt: string | undefined;
  let customTitle: string | undefined;
  let aiTitle: string | undefined;
  let summary: string | undefined;

  for (const { value: record } of parseJsonl(text)) {
    const type = record.type;
    if (type === "custom-title") customTitle = str(record.customTitle) ?? customTitle;
    if (type === "ai-title") aiTitle = str(record.aiTitle) ?? aiTitle;
    if (type === "summary") summary = str(record.summary) ?? summary;
    if (type !== "user" && type !== "assistant") continue;
    // Main transcripts can contain inline sidechain records from older versions; subagent files contain only those.
    if (!isSubagent && (record.isSidechain === true || record.agentId !== undefined)) continue;
    if (record.isMeta === true) continue;
    const uuid = str(record.uuid);
    if (!uuid || seen.has(uuid)) continue;
    seen.add(uuid);
    nativeSessionId ??= str(record.sessionId);
    agentId ??= str(record.agentId);
    project ??= str(record.cwd);
    const timestamp = str(record.timestamp);
    createdAt ??= timestamp;
    updatedAt = timestamp ?? updatedAt;
    const message = obj(record.message);
    if (!message) continue;
    const content = message.content;
    const blocks = typeof content === "string" ? [{ type: "text", text: content }] : arr(content).map(obj).filter((b) => b !== undefined);

    if (type === "user") {
      const results = blocks.filter((block) => block.type === "tool_result");
      for (const result of results) {
        const call = toolIndex.get(str(result.tool_use_id) ?? "");
        const existing = call && messages[call.at];
        if (!call || !existing) continue;
        const isError = result.is_error === true;
        messages[call.at] = {
          ...existing,
          isError,
          text: toolText(existing.toolName ?? "tool", call.input, describeOutput(result.content), isError),
        };
      }
      if (results.length > 0 || record.toolUseResult != null) continue;
      let prose = cleanText(blocks.filter((b) => b.type === "text").map((b) => str(b.text) ?? "").join("\n\n"), "user");
      if (!prose && blocks.some((b) => b.type === "image" || b.type === "document")) prose = "[User attachment; content omitted]";
      if (prose) messages.push({ nativeId: uuid, role: "user", text: prose, timestamp });
      continue;
    }

    const messageId = str(message.id) ?? uuid;
    for (const block of blocks) {
      if (block.type === "text") {
        const prose = cleanText(str(block.text) ?? "", "assistant");
        if (!prose) continue;
        const previous = messages.at(-1);
        // Streaming writes one record per content block; records sharing message.id form one message.
        if (previous?.role === "assistant" && previous.nativeId === messageId) {
          messages[messages.length - 1] = { ...previous, text: `${previous.text}\n\n${prose}`, timestamp };
        } else {
          messages.push({ nativeId: messageId, role: "assistant", text: prose, timestamp });
        }
      } else if (block.type === "tool_use") {
        const id = str(block.id) ?? `${uuid}:tool`;
        const name = str(block.name) ?? "tool";
        const input = describeInput(block.input);
        toolIndex.set(id, { at: messages.length, input });
        messages.push({ nativeId: id, role: "tool", toolName: name, text: toolText(name, input, undefined), timestamp });
      }
    }
  }

  const fileId = basename(path, ".jsonl");
  if (isSubagent) {
    const parentId = nativeSessionId ?? basename(dirname(dirname(path)));
    const childId = `${parentId}/${agentId ? `agent-${agentId}` : fileId}`;
    if (messages.length === 0) return undefined;
    return {
      source: "claude", nativeId: childId, project, createdAt, updatedAt, messages,
      title: firstPrompt(messages), parentKey: sessionKey("claude", parentId), relation: "subagent",
    };
  }
  if (messages.length === 0) return undefined;
  return {
    source: "claude", nativeId: nativeSessionId ?? fileId, project, createdAt, updatedAt, messages,
    title: customTitle ?? aiTitle ?? summary ?? firstPrompt(messages),
  };
}

export function firstPrompt(messages: readonly NormalizedMessage[]): string | undefined {
  const prompt = messages.find((message) => message.role === "user")?.text;
  if (!prompt) return undefined;
  const line = prompt.replace(/\s+/g, " ").trim();
  return line.length > 80 ? `${line.slice(0, 79)}…` : line;
}
