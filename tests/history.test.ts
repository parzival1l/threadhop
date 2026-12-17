import { appendFileSync, rmSync, utimesSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { Schema } from "effect";
import { ApiError, OPERATIONS, type OperationName } from "../src/api/contract.js";
import { openHistory, type History } from "../src/app.js";
import { makeHistoryHome, type HistoryHome } from "./helpers/history-home.js";

let home: HistoryHome;
let history: History;

beforeEach(async () => {
  home = makeHistoryHome();
  history = openHistory({ path: join(home.root, "index", "history.db"), adapters: home.adapters, freshnessMs: 60_000 });
  await history.service.call("refresh", {});
});
afterEach(() => {
  history.close();
  home.cleanup();
});

const read = (session: string, input: Record<string, unknown> = {}) =>
  history.service.call("read_session", { session, ...input });
const texts = async (session: string) =>
  (await read(session)).exchanges.flatMap((e) => e.messages.map((m) => `${m.role}: ${m.text}`));

describe("source adapters", () => {
  it("indexes every source with subagent and fork lineage", async () => {
    const { sessions } = await history.service.call("list_sessions", { includeChildren: true, limit: 100 });
    const byKey = new Map(sessions.map((s) => [s.key, s]));
    expect([...byKey.keys()].sort()).toEqual([
      "claude:demo-session",
      "codex:0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b",
      "codex:0199a1b2-ffff-7e5f-8a9b-0c1d2e3f4a5c",
      "codex:5d1e2f30-aaaa-4b5c-8d9e-0f1a2b3c4d5e",
      "opencode:ses_458ddb97fffeHo44OiISqoKMEG",
      "opencode:ses_d86da04cfffemSi2AuIyI480cc",
      "opencode:ses_d86daf6ffffeuWQICogSUisGaa",
      "pi:5f0c2a1e-7b3d-4c8e-9a6f-1b2c3d4e5f60",
    ]);
    expect(byKey.get("codex:0199a1b2-ffff-7e5f-8a9b-0c1d2e3f4a5c")).toMatchObject({
      parentKey: "codex:0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b", relation: "subagent",
    });
    expect(byKey.get("opencode:ses_d86da04cfffemSi2AuIyI480cc")).toMatchObject({
      parentKey: "opencode:ses_d86daf6ffffeuWQICogSUisGaa", relation: "subagent",
    });
    // Children are hidden from the default list.
    const top = await history.service.call("list_sessions", { limit: 100 });
    expect(top.sessions.every((s) => s.parentKey === null)).toBe(true);
  });

  it("reads only Pi's current branch", async () => {
    const all = (await texts("pi:5f0c2a1e-7b3d-4c8e-9a6f-1b2c3d4e5f60")).join("\n");
    expect(all).not.toContain("ABANDONED BRANCH");
    expect(all).toContain("Make the Redis check non-fatal");
  });

  it("keeps Codex prompts once and drops injected context", async () => {
    const lines = await texts("codex:0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b");
    expect(lines.filter((l) => l.startsWith("user:"))).toEqual([
      "user: Which route handlers in src/routes still use the old `router.get` callback style? Just list them.",
      "user: Thanks. Should I convert them to the `defineRoute` helper or leave them?",
    ]);
    expect(lines.join("\n")).not.toMatch(/environment_context|AGENTS\.md/);
    expect(lines.filter((l) => l.startsWith("assistant: Two handlers"))).toHaveLength(1);
  });

  it("reads legacy Codex rollouts and marks failed tools", async () => {
    const result = await read("codex:5d1e2f30-aaaa-4b5c-8d9e-0f1a2b3c4d5e", { tools: "full" });
    const messages = result.exchanges.flatMap((e) => e.messages);
    expect(messages.map((m) => m.role)).toEqual(["user", "tool", "assistant"]);
    expect(messages[1]).toMatchObject({ isError: true });
    expect(messages[1]?.text).toContain("ALTER COLUMN is not supported");
  });

  it("hides OpenCode's injected text in every layout", async () => {
    expect((await texts("opencode:ses_d86daf6ffffeuWQICogSUisGaa")).join("\n")).not.toContain("background-result");
    const legacy = await texts("opencode:ses_458ddb97fffeHo44OiISqoKMEG");
    expect(legacy[0]).toBe("user: Why does the lint step fail in CI? See @package.json");
    expect(legacy.join("\n")).not.toContain("Called the Read tool");
  });

  it("leaves Claude sidechains and tool results out of the conversation text", async () => {
    const lines = await texts("claude:demo-session");
    expect(lines.join("\n")).not.toContain("SUBAGENT OUTPUT");
    expect(lines).toContain("tool: Read: index.ts");
  });
});

describe("indexer", () => {
  it("re-reads only changed files and bumps the session revision", async () => {
    const path = join(home.claude, "projects", "-home-dev-demo", "demo-session.jsonl");
    const before = await read("claude:demo-session");
    const quiet = await history.service.call("refresh", {});
    expect(quiet.indexed).toBe(0);

    appendFileSync(path, `${JSON.stringify({ type: "user", uuid: "u9", sessionId: "demo-session", message: { role: "user", content: "Follow-up question" } })}\n`);
    utimesSync(path, new Date(), new Date(Date.now() + 5000));
    const report = await history.service.call("refresh", {});
    expect(report.indexed).toBe(1);
    const after = await read("claude:demo-session", { revision: before.revision });
    expect(after.changedSinceRevision).toBe(true);
    expect(after.session.exchangeCount).toBe(before.session.exchangeCount + 1);
  });

  it("keeps deleted sessions readable and keeps bookmarks across reindexing", async () => {
    const bookmark = await history.service.call("add_bookmark", { session: "pi:5f0c2a1e", note: "keep" });
    rmSync(home.pi, { recursive: true });
    await history.service.call("refresh", {});
    const result = await read("pi:5f0c2a1e-7b3d-4c8e-9a6f-1b2c3d4e5f60");
    expect(result.session.missing).toBe(true);
    const { bookmarks } = await history.service.call("list_bookmarks", {});
    expect(bookmarks).toEqual([expect.objectContaining({ id: bookmark.id, note: "keep", exchange: 2 })]);
  });
});

describe("history service", () => {
  it("returns exactly the exchanges asked for, with nothing trimmed", async () => {
    const key = "codex:0199a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b";
    const whole = await read(key);
    expect(whole.exchanges.map((e) => e.index)).toEqual([1, 2]);
    expect((await read(key, { last: 1 })).exchanges.map((e) => e.index)).toEqual([2]);
    expect((await read(key, { from: 1, to: 1 })).exchanges.map((e) => e.index)).toEqual([1]);
    expect((await read(key, { last: 5 })).exchanges).toEqual(whole.exchanges);
    // Tool output is kept in full when asked for, and as a one-line summary by default.
    const full = await read(key, { from: 1, to: 1, tools: "full" });
    const tool = full.exchanges[0]?.messages.find((m) => m.role === "tool");
    expect(tool?.text).toContain("src/routes/orders.ts:22");
    expect(whole.exchanges[0]?.messages.find((m) => m.role === "tool")?.text).not.toContain("\n");
  });

  it("searches across agents and pages without gaps or duplicates", async () => {
    const all = await history.service.call("search", { query: "health", limit: 50 });
    expect(new Set(all.hits.map((h) => h.session.source))).toEqual(new Set(["opencode", "pi"]));
    const paged: string[] = [];
    let cursor: string | undefined;
    do {
      const page: Awaited<ReturnType<typeof history.service.call<"search">>> =
        await history.service.call("search", { query: "health", limit: 2, ...(cursor ? { cursor } : {}) });
      paged.push(...page.hits.map((h) => h.ref));
      cursor = page.nextCursor;
    } while (cursor);
    expect(paged).toEqual(all.hits.map((h) => h.ref));
  });

  it("treats query punctuation as text, not FTS syntax", async () => {
    const result = await history.service.call("search", { query: "config.healthDb OR (NEAR" });
    expect(result.hits).toEqual([]);
  });

  it("returns results that match each operation's published output schema exactly", async () => {
    const bookmark = await history.service.call("add_bookmark", { session: "codex:0199a1b2-c3d4" });
    const calls: [OperationName, Record<string, unknown>][] = [
      ["list_sessions", { includeChildren: true }],
      ["search", { query: "health", roles: ["user", "assistant", "tool"] }],
      ["read_session", { session: "opencode:ses_d86daf6ffffeuWQICogSUisGaa", tools: "full", revision: 0 }],
      ["session_lineage", { session: "codex:0199a1b2-ffff" }],
      ["list_bookmarks", {}],
      ["status", {}],
      ["refresh", {}],
      ["remove_bookmark", { id: bookmark.id }],
    ];
    expect(() => Schema.decodeUnknownSync(OPERATIONS.add_bookmark.output as Schema.Schema<unknown>, { onExcessProperty: "error" })(bookmark)).not.toThrow();
    for (const [name, input] of calls) {
      const result = await history.service.call(name, input);
      const decode = Schema.decodeUnknownSync(OPERATIONS[name].output as Schema.Schema<unknown>, { onExcessProperty: "error" });
      expect(() => decode(result), name).not.toThrow();
    }
  });

  it.each([
    ["read_session", { session: "zz" }, "not_found"],
    ["read_session", { session: "opencode:ses_d86" }, "ambiguous"],
    ["read_session", { session: "pi:5f0c2a1e", last: 1, from: 1 }, "invalid_input"],
    ["search", { query: "health", cursor: "not-a-cursor" }, "invalid_input"],
    ["list_sessions", { limit: 0 }, "invalid_input"],
    ["list_sessions", { unknown: true }, "invalid_input"],
  ] as const)("rejects %s %j with %s", async (name, input, code) => {
    await expect(history.service.call(name, input)).rejects.toSatisfy(
      (error: unknown) => error instanceof ApiError && error.code === code,
    );
  });
});
