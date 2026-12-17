import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import type { DaemonState } from "../src/daemon.js";
import { makeHistoryHome, type HistoryHome } from "./helpers/history-home.js";

const cli = fileURLToPath(new URL("../dist/cli.js", import.meta.url));
let home: HistoryHome;
let client: Client;
let state: DaemonState;

beforeAll(async () => {
  execFileSync(process.execPath, [
    fileURLToPath(new URL("../node_modules/typescript/bin/tsc", import.meta.url)), "--project", "tsconfig.build.json",
  ], { cwd: fileURLToPath(new URL("..", import.meta.url)), stdio: "pipe", timeout: 30_000 });
  home = makeHistoryHome();
  client = new Client({ name: "test", version: "0" });
  // The MCP command starts the daemon itself; sources are found through the agents' own env overrides.
  await client.connect(new StdioClientTransport({
    command: process.execPath,
    args: [cli, "mcp"],
    env: {
      PATH: process.env.PATH ?? "",
      HOME: home.root,
      THREADHOP_HOME: join(home.root, "threadhop"),
      CLAUDE_CONFIG_DIR: home.claude,
      CODEX_HOME: home.codex,
      XDG_DATA_HOME: home.root,
      PI_CODING_AGENT_SESSION_DIR: home.pi,
    },
    stderr: "pipe",
  }));
  state = JSON.parse(readFileSync(join(home.root, "threadhop", "daemon.json"), "utf8")) as DaemonState;
}, 60_000);

afterAll(async () => {
  await client?.close();
  if (state) {
    try { process.kill(state.pid, "SIGTERM"); } catch { /* already stopped */ }
  }
  home?.cleanup();
});

describe("MCP over the daemon", () => {
  it("lists the agent-facing tools only, with generated input schemas", async () => {
    const { tools } = await client.listTools();
    expect(tools.map((tool) => tool.name).sort()).toEqual([
      "add_bookmark", "list_bookmarks", "list_sessions", "read_session", "remove_bookmark", "search",
      "session_lineage",
    ]);
    const read = tools.find((tool) => tool.name === "read_session");
    expect(read?.inputSchema.required).toEqual(["session"]);
    expect(JSON.stringify(read?.inputSchema)).not.toContain("$ref");
    expect(read?.outputSchema?.required).toEqual(["session", "revision", "exchanges"]);
  });

  it("searches, reads, and bookmarks through tool calls", async () => {
    const search = await client.callTool({ name: "search", arguments: { query: "defineRoute" } });
    const hit = (search.structuredContent as { hits: { ref: string; session: { key: string }; exchange: number }[] }).hits[0];
    expect(hit?.session.key).toBe("codex:0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b");

    const read = await client.callTool({ name: "read_session", arguments: { session: hit!.session.key, from: hit!.exchange, to: hit!.exchange } });
    const text = (read.content as { text: string }[])[0]?.text ?? "";
    expect(text).toContain("## Exchange 2");
    expect(text).toContain("Convert them.");

    const lineage = await client.callTool({ name: "session_lineage", arguments: { session: hit!.session.key } });
    expect((lineage.content as { text: string }[])[0]?.text).toContain("codex:0199a1b2-ffff-7e5f-8a9b-0c1d2e3f4a5c");

    await client.callTool({ name: "add_bookmark", arguments: { ref: hit!.ref, note: "routing decision" } });
    const recall = await client.callTool({ name: "list_bookmarks", arguments: { query: "routing" } });
    expect((recall.structuredContent as { bookmarks: { ref: string }[] }).bookmarks.map((b) => b.ref)).toEqual([hit!.ref]);
  });

  it("announces bookmark changes made through MCP on the events stream", async () => {
    const controller = new AbortController();
    const response = await fetch(`http://127.0.0.1:${state.port}/v1/events`, {
      headers: { authorization: `Bearer ${state.token}` }, signal: controller.signal,
    });
    const reader = response.body!.getReader();
    const added = await client.callTool({ name: "add_bookmark", arguments: { session: "pi:5f0c2a1e" } });
    const id = (added.structuredContent as { id: number }).id;
    let received = "";
    while (!received.includes("event: bookmarks_changed")) {
      const { value, done } = await reader.read();
      if (done) break;
      received += new TextDecoder().decode(value);
    }
    controller.abort();
    expect(received).toContain(`event: bookmarks_changed\ndata: {"ids":[${id}]}`);
  });

  it("returns tool errors instead of failing the call", async () => {
    const result = await client.callTool({ name: "read_session", arguments: { session: "nope-nope" } });
    expect(result.isError).toBe(true);
    expect((result.content as { text: string }[])[0]?.text).toMatch(/^not_found:/);
  });

  it("requires the token and refuses browser origins on the HTTP API", async () => {
    const url = `http://127.0.0.1:${state.port}/v1/list_sessions`;
    expect((await fetch(url, { method: "POST", body: "{}" })).status).toBe(401);
    const auth = { authorization: `Bearer ${state.token}` };
    expect((await fetch(url, { method: "POST", body: "{}", headers: { ...auth, origin: "https://evil.example" } })).status).toBe(401);
    const ok = await fetch(url, { method: "POST", body: "{}", headers: auth });
    expect(ok.status).toBe(200);
    const spec = await (await fetch(`http://127.0.0.1:${state.port}/v1/openapi.json`, { headers: auth })).json() as { paths: Record<string, unknown> };
    expect(Object.keys(spec.paths)).toContain("/v1/read_session");
    const readResponse = (spec.paths["/v1/read_session"] as { post: { responses: Record<string, { content: Record<string, { schema: { required?: string[] } }> }> } })
      .post.responses["200"]?.content["application/json"]?.schema;
    expect(readResponse?.required).toEqual(["session", "revision", "exchanges"]);
  });
});
