import { parseArgs } from "node:util";
import { Effect, Either } from "effect";
import { readClaudeTranscript } from "./claude-transcript.js";
import { renderTurns, selectLastTurns } from "./turns.js";
import { ApiError, type OperationName } from "./api/contract.js";
import { render } from "./api/render.js";
import { connect } from "./client.js";

const usage = `Usage: threadhop-next <command> [options]

History (served by a background daemon that indexes Claude Code, Codex, OpenCode, and Pi):
  sessions [--source S] [--project P] [--query Q] [--all] [--limit N]
  search <words...> [--source S] [--project P] [--session S] [--tools] [--limit N]
  read <session> [--last N] [--from A] [--to B] [--budget CHARS] [--tool-output summary|full|none]
  message <ref> [--offset N] [--length N]
  lineage <session>
  bookmark <ref|session> [--note TEXT]
  bookmarks [--query Q] [--session S]
  unbookmark <id>
  status | refresh
  Add --json to print the structured result. Pass --cursor to continue a list.

Servers:
  daemon                Run the history daemon in the foreground.
  mcp                   Serve the history tools over MCP on stdio (starts the daemon if needed).

Single file:
  peek <transcript.jsonl> [--last N]   Read the last N main-agent turns (default: 1).

Use --help for this message.`;

async function runPeek(args: string[]): Promise<number> {
  let path: string;
  let count: number;
  try {
    const { values, positionals } = parseArgs({
      args,
      allowPositionals: true,
      strict: true,
      options: {
        last: { type: "string", default: "1" },
        help: { type: "boolean", short: "h" },
      },
    });
    if (values.help || args.length === 0) {
      console.log(usage);
      return 0;
    }
    const [command, file] = positionals;
    if (command !== "peek" || !file || positionals.length !== 2) {
      throw new Error("Expected peek and exactly one transcript path.");
    }
    count = Number(values.last);
    if (!/^[1-9]\d*$/.test(values.last) || !Number.isSafeInteger(count)) {
      throw new Error("--last must be a positive safe integer.");
    }
    path = file;
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    console.error(usage);
    return 2;
  }

  const result = await Effect.runPromise(Effect.either(readClaudeTranscript(path)));
  if (Either.isLeft(result)) {
    console.error(result.left.message);
    return 1;
  }
  const { turns, diagnostics } = result.right;
  const first = diagnostics[0];
  if (first) {
    console.error(`Skipped ${diagnostics.length} record(s); first at line ${first.line}: ${first.reason}`);
  }
  if (turns.length === 0) {
    console.error("No main-agent turns found in this transcript.");
    return 1;
  }
  console.log(renderTurns(selectLastTurns(turns, count)));
  return 0;
}


const HISTORY_OPTIONS = {
  source: { type: "string" }, project: { type: "string" }, query: { type: "string" }, session: { type: "string" },
  all: { type: "boolean" }, tools: { type: "boolean" }, limit: { type: "string" }, cursor: { type: "string" },
  last: { type: "string" }, from: { type: "string" }, to: { type: "string" }, budget: { type: "string" },
  "tool-output": { type: "string" }, offset: { type: "string" }, length: { type: "string" }, note: { type: "string" },
  json: { type: "boolean" }, help: { type: "boolean", short: "h" },
} as const;

/** Maps command-line arguments to an operation and its input. The daemon validates the values. */
function historyRequest(command: string, args: string[]): { name: OperationName; input: Record<string, unknown>; json: boolean } {
  const { values, positionals } = parseArgs({ args, allowPositionals: true, strict: true, options: HISTORY_OPTIONS });
  const int = (value: string | undefined, flag: string) => {
    if (value === undefined) return undefined;
    if (!/^\d+$/.test(value)) throw new Error(`--${flag} must be a non-negative integer.`);
    return Number(value);
  };
  const one = (what: string) => {
    if (positionals.length !== 1 || !positionals[0]) throw new Error(`Expected exactly one ${what}.`);
    return positionals[0];
  };
  const none = () => {
    if (positionals.length > 0) throw new Error(`Unexpected argument: ${positionals[0]}`);
  };
  const defined = (input: Record<string, unknown>) =>
    Object.fromEntries(Object.entries(input).filter(([, value]) => value !== undefined));
  const page = { limit: int(values.limit, "limit"), cursor: values.cursor };
  const json = values.json === true;
  switch (command) {
    case "sessions":
      none();
      return { name: "list_sessions", json, input: defined({ source: values.source, project: values.project, query: values.query,
        includeChildren: values.all, ...page }) };
    case "search":
      if (positionals.length === 0) throw new Error("Expected words to search for.");
      return { name: "search", json, input: defined({ query: positionals.join(" "), source: values.source, project: values.project,
        session: values.session, roles: values.tools ? ["user", "assistant", "tool"] : undefined, ...page }) };
    case "read":
      return { name: "read_session", json, input: defined({ session: one("session"), last: int(values.last, "last"),
        from: int(values.from, "from"), to: int(values.to, "to"), budget: int(values.budget, "budget"), tools: values["tool-output"] }) };
    case "message":
      return { name: "read_message", json, input: defined({ ref: one("message ref"), offset: int(values.offset, "offset"),
        length: int(values.length, "length") }) };
    case "lineage":
      return { name: "session_lineage", json, input: { session: one("session") } };
    case "bookmark": {
      const target = one("message ref or session");
      return { name: "add_bookmark", json, input: defined({ ...(target.includes("#") ? { ref: target } : { session: target }), note: values.note }) };
    }
    case "bookmarks":
      none();
      return { name: "list_bookmarks", json, input: defined({ query: values.query, session: values.session, ...page }) };
    case "unbookmark":
      return { name: "remove_bookmark", json, input: { id: int(one("bookmark ID"), "id") } };
    case "status":
    case "refresh":
      none();
      return { name: command, json, input: {} };
    default:
      throw new Error(`Unknown command: ${command}`);
  }
}

const HISTORY_COMMANDS = new Set(["sessions", "search", "read", "message", "lineage", "bookmark", "bookmarks", "unbookmark", "status", "refresh"]);

async function main(args: string[]): Promise<number> {
  const [command, ...rest] = args;
  if (command === undefined || command === "--help" || command === "-h") {
    console.log(usage);
    return 0;
  }
  if (command === "peek") return runPeek(args);
  if (command === "daemon") {
    const { startDaemon } = await import("./daemon.js");
    const daemon = await startDaemon();
    console.error(`ThreadHop daemon listening on 127.0.0.1:${daemon.state.port} (pid ${daemon.state.pid})`);
    await new Promise<void>((resolve) => {
      for (const signal of ["SIGINT", "SIGTERM"] as const) process.once(signal, () => resolve());
    });
    await daemon.close();
    return 0;
  }
  if (command === "mcp") {
    const { runMcpStdio } = await import("./mcp.js");
    await runMcpStdio(await connect());
    return 0;
  }
  if (!HISTORY_COMMANDS.has(command)) {
    console.error(`Unknown command: ${command}`);
    console.error(usage);
    return 2;
  }
  let request: ReturnType<typeof historyRequest>;
  try {
    request = historyRequest(command, rest);
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    console.error(usage);
    return 2;
  }
  try {
    const result = await (await connect()).call(request.name, request.input);
    console.log(request.json ? JSON.stringify(result, null, 2) : render(request.name, result));
    return 0;
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    return error instanceof ApiError && error.code === "invalid_input" ? 2 : 1;
  }
}

const code = await main(process.argv.slice(2));
// The MCP server keeps running on stdin; every other command ends here.
if (process.argv[2] !== "mcp") process.exitCode = code;
