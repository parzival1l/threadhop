import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import { join } from "node:path";
import {
  describeInput, describeOutput, type NormalizedMessage, type NormalizedSession, type SourceAdapter, sessionKey,
  toolText,
} from "../history/model.js";
import { firstPrompt } from "./claude.js";
import { arr, fileUnits, obj, parseJsonl, str, walkFiles } from "./files.js";

// Codex writes one rollout per thread under $CODEX_HOME/sessions/YYYY/MM/DD/ and
// moves archived ones to archived_sessions/. Thread names live in session_index.jsonl.
// Compressed (.jsonl.zst) rollouts are not read yet.
export function codexAdapter(home = process.env.CODEX_HOME ?? join(homedir(), ".codex")): SourceAdapter {
  let names: Map<string, string> | undefined;
  return {
    name: "codex",
    async discover() {
      names = undefined;
      const keep = (path: string) => /rollout-.*\.jsonl$/.test(path);
      const paths = [
        ...await walkFiles(join(home, "sessions"), keep, 3),
        ...await walkFiles(join(home, "archived_sessions"), keep, 0),
      ];
      // A rename only touches session_index.jsonl, so fold its state into every fingerprint.
      const [index] = await fileUnits("codex", [join(home, "session_index.jsonl")]);
      return (await fileUnits("codex", paths)).map((unit) => ({
        ...unit, fingerprint: `${unit.fingerprint}|${index?.fingerprint ?? ""}`,
      }));
    },
    async load(unit) {
      names ??= await readThreadNames(join(home, "session_index.jsonl"));
      const session = parseCodexRollout(await readFile(unit.locator, "utf8"), names);
      return session ? [session] : [];
    },
  };
}

async function readThreadNames(path: string): Promise<Map<string, string>> {
  const names = new Map<string, string>();
  try {
    for (const { value } of parseJsonl(await readFile(path, "utf8"))) {
      const id = str(value.id);
      if (!id) continue;
      const name = typeof value.thread_name === "string" ? value.thread_name.trim() : "";
      if (name) names.set(id, name);
      else names.delete(id); // The last entry wins, including a cleared name.
    }
  } catch {
    // No index yet.
  }
  return names;
}

// Text codex injects as user-role input. Codex's own is_contextual_user_fragment uses the same markers.
const INJECTED = [
  "<environment_context>", "<user_instructions>", "# AGENTS.md instructions", "<INSTRUCTIONS>", "<user_shell_command>",
  "<turn_aborted>", "<subagent_notification>", "<skill>", "<hook_prompt>",
];
const isInjected = (text: string) => INJECTED.some((marker) => text.trimStart().startsWith(marker));

const textOf = (content: unknown, types: readonly string[]) => arr(content).map(obj)
  .filter((part) => part !== undefined && types.includes(String(part.type)))
  .map((part) => str(part?.text) ?? "").join("\n\n").trim();

export function parseCodexRollout(text: string, names: ReadonlyMap<string, string> = new Map()): NormalizedSession | undefined {
  const records = parseJsonl(text);
  const meta = obj(records.find((record) => record.value.type === "session_meta")?.value.payload);
  const nativeId = str(meta?.id);
  if (!meta || !nativeId) return undefined;

  // A spawned child may start with a copy of its parent's lines; its own history starts here.
  const startOrdinal = typeof meta.subagent_history_start_ordinal === "number" ? meta.subagent_history_start_ordinal : 0;
  const ownRecords = records.filter(({ value }) => typeof value.ordinal !== "number" || value.ordinal >= startOrdinal);

  // Human prompts come from events, which codex writes only for real input:
  // item_completed/UserMessage in paginated files, user_message in legacy files.
  const promptEvents = ownRecords.filter(({ value }) => {
    const payload = obj(value.payload);
    return value.type === "event_msg" && (payload?.type === "user_message"
      || (payload?.type === "item_completed" && obj(payload.item)?.type === "UserMessage"));
  });
  const usePromptEvents = promptEvents.length > 0;

  const messages: NormalizedMessage[] = [];
  const tools = new Map<string, { at: number; input: string }>();
  const addTool = (callId: string, name: string, input: string, timestamp: string | undefined) => {
    tools.set(callId, { at: messages.length, input });
    messages.push({ nativeId: callId, role: "tool", toolName: name, text: toolText(name, input, undefined), timestamp });
  };

  for (const { line, value } of ownRecords) {
    const payload = obj(value.payload);
    if (!payload) continue;
    const timestamp = str(value.timestamp);

    if (value.type === "event_msg") {
      if (!usePromptEvents) continue;
      if (payload.type === "user_message") {
        const prompt = (str(payload.message) ?? "").trim();
        if (prompt && !isInjected(prompt)) messages.push({ nativeId: `L${line}`, role: "user", text: prompt, timestamp });
      } else if (payload.type === "item_completed") {
        const item = obj(payload.item);
        if (item?.type !== "UserMessage") continue;
        const prompt = textOf(item.content, ["text"]);
        if (prompt) messages.push({ nativeId: str(item.id) ?? `L${line}`, role: "user", text: prompt, timestamp });
      }
      continue;
    }
    if (value.type !== "response_item") continue;

    switch (payload.type) {
      case "message": {
        if (payload.role === "assistant") {
          const reply = textOf(payload.content, ["output_text"]);
          if (reply) messages.push({ nativeId: str(payload.id) ?? `L${line}`, role: "assistant", text: reply, timestamp });
        } else if (payload.role === "user" && !usePromptEvents) {
          const parts = arr(payload.content).map(obj).filter((part) => part?.type === "input_text")
            .map((part) => str(part?.text) ?? "").filter((part) => part.trim() && !isInjected(part));
          const prompt = parts.join("\n\n").trim();
          if (prompt) messages.push({ nativeId: `L${line}`, role: "user", text: prompt, timestamp });
        }
        break;
      }
      case "function_call":
      case "custom_tool_call": {
        const callId = str(payload.call_id) ?? `L${line}`;
        addTool(callId, str(payload.name) ?? "tool", describeInput(payload.arguments ?? payload.input), timestamp);
        break;
      }
      case "local_shell_call": {
        const command = arr(obj(payload.action)?.command).filter((part) => typeof part === "string").join(" ");
        addTool(str(payload.call_id) ?? str(payload.id) ?? `L${line}`, "shell", command, timestamp);
        break;
      }
      case "function_call_output":
      case "custom_tool_call_output": {
        const call = tools.get(str(payload.call_id) ?? "");
        const existing = call && messages[call.at];
        if (!call || !existing) break;
        // Legacy rollouts store a JSON string {output, metadata: {exit_code}}; current ones store plain text.
        let raw: unknown = payload.output;
        let exitCode: unknown;
        if (typeof raw === "string" && raw.startsWith("{")) {
          try {
            const parsed = obj(JSON.parse(raw));
            if (parsed && "output" in parsed) { raw = parsed.output; exitCode = obj(parsed.metadata)?.exit_code; }
          } catch {
            // Plain text that happens to start with a brace.
          }
        }
        const output = describeOutput(raw);
        const exit = typeof exitCode === "number" ? String(exitCode) : /Process exited with code (\d+)/.exec(output)?.[1];
        const isError = exit !== undefined && exit !== "0";
        messages[call.at] = { ...existing, isError, text: toolText(existing.toolName ?? "tool", call.input, output, isError) };
        break;
      }
      default:
        break;
    }
  }
  if (messages.length === 0) return undefined;

  const source = obj(meta.source);
  const spawn = obj(obj(source?.subagent)?.thread_spawn);
  const parentId = str(meta.parent_thread_id) ?? str(spawn?.parent_thread_id) ?? str(meta.forked_from_id);
  const relation = parentId ? (str(meta.parent_thread_id) || spawn ? "subagent" as const : "fork" as const) : undefined;
  const nickname = str(meta.agent_nickname) ?? str(spawn?.agent_nickname);
  const prompt = firstPrompt(messages);
  return {
    source: "codex",
    nativeId,
    project: str(meta.cwd),
    title: names.get(nativeId) ?? (nickname && prompt ? `${nickname}: ${prompt}` : prompt),
    createdAt: str(meta.timestamp),
    updatedAt: str(records.at(-1)?.value.timestamp) ?? str(meta.timestamp),
    messages,
    ...(parentId && parentId !== nativeId ? { parentKey: sessionKey("codex", parentId), relation } : {}),
  };
}
