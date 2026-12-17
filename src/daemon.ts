import { randomBytes, timingSafeEqual } from "node:crypto";
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import type { AddressInfo } from "node:net";
import { dirname } from "node:path";
import { ApiError, type ErrorCode, OPERATIONS, type OperationName, VERSION } from "./api/contract.js";
import { openApiDocument } from "./api/openapi.js";
import { daemonStatePath, type History, openHistory, threadhopHome } from "./app.js";
import type { SourceAdapter } from "./history/model.js";

// The local history daemon: one process owns the index, scans sources in the
// background, and serves every client (CLI, MCP, a native UI) over HTTP on
// 127.0.0.1. Clients find it through daemon.json, which holds the port and a
// bearer token and is readable only by the current user.

export interface DaemonState {
  readonly pid: number;
  readonly port: number;
  readonly token: string;
  readonly version: string;
  readonly startedAt: string;
}

const STATUS: Record<ErrorCode, number> = { invalid_input: 400, unauthorized: 401, not_found: 404, ambiguous: 409, internal: 500 };
const MAX_BODY = 1_000_000;

export interface RunningDaemon {
  readonly state: DaemonState;
  readonly history: History;
  close(): Promise<void>;
}

export async function startDaemon(options: {
  home?: string;
  port?: number;
  scanIntervalMs?: number;
  adapters?: readonly SourceAdapter[];
} = {}): Promise<RunningDaemon> {
  const home = options.home ?? threadhopHome();
  const statePath = daemonStatePath(home);
  const listeners = new Set<ServerResponse>();
  const broadcast = (event: string, data: unknown) => {
    const message = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
    for (const listener of listeners) listener.write(message);
  };
  const history = openHistory({
    path: `${home}/history.db`,
    ...(options.adapters ? { adapters: options.adapters } : {}),
    onChange: (keys) => broadcast("sessions_changed", { keys }),
    onBookmarksChange: (ids) => broadcast("bookmarks_changed", { ids }),
  });
  const token = randomBytes(24).toString("base64url");
  const expected = Buffer.from(`Bearer ${token}`);
  const authorized = (request: IncomingMessage) => {
    const given = Buffer.from(request.headers.authorization ?? "");
    return given.length === expected.length && timingSafeEqual(given, expected);
  };

  const server = createServer((request, response) => {
    void handle(request, response).catch((error: unknown) => {
      const apiError = error instanceof ApiError ? error : new ApiError("internal", error instanceof Error ? error.message : String(error));
      if (!response.headersSent) send(response, STATUS[apiError.code], { error: { code: apiError.code, message: apiError.message } });
      else response.end();
    });
  });

  async function handle(request: IncomingMessage, response: ServerResponse) {
    const url = new URL(request.url ?? "/", "http://127.0.0.1");
    // Browsers send Origin; a page on another site must not read local history through this port.
    if (request.headers.origin) throw new ApiError("unauthorized", "Cross-origin requests are not accepted.");
    if (url.pathname === "/health") return send(response, 200, { ok: true, version: VERSION, pid: process.pid });
    if (!authorized(request)) throw new ApiError("unauthorized", "Missing or wrong bearer token; read it from daemon.json.");
    if (request.method === "GET" && url.pathname === "/v1/openapi.json") return send(response, 200, openApiDocument());
    if (request.method === "GET" && url.pathname === "/v1/events") {
      response.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache", connection: "keep-alive" });
      response.write(": connected\n\n");
      listeners.add(response);
      request.on("close", () => listeners.delete(response));
      return;
    }
    const name = url.pathname.startsWith("/v1/") ? url.pathname.slice(4) : "";
    if (request.method !== "POST" || !Object.hasOwn(OPERATIONS, name)) throw new ApiError("not_found", `No route ${request.method} ${url.pathname}`);
    const body = await readBody(request);
    send(response, 200, await history.service.call(name as OperationName, body));
  }

  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(options.port ?? 0, "127.0.0.1", resolve);
  });
  const state: DaemonState = {
    pid: process.pid,
    port: (server.address() as AddressInfo).port,
    token,
    version: VERSION,
    startedAt: new Date().toISOString(),
  };
  mkdirSync(dirname(statePath), { recursive: true });
  writeFileSync(statePath, JSON.stringify(state), { mode: 0o600 });

  // Index right away, then keep checking. Discovery is stat calls, so frequent scans are cheap.
  void history.service.call("refresh", {}).catch(() => undefined);
  const timer = setInterval(() => void history.service.call("refresh", {}).catch(() => undefined), options.scanIntervalMs ?? 5000);
  timer.unref();

  return {
    state,
    history,
    async close() {
      clearInterval(timer);
      for (const listener of listeners) listener.end();
      await new Promise<void>((resolve) => server.close(() => resolve()));
      server.closeAllConnections();
      await history.indexer.scan().catch(() => undefined); // let a scan in flight finish before closing the database
      history.close();
      try {
        const current = JSON.parse(readFileSync(statePath, "utf8")) as DaemonState;
        if (current.pid === state.pid && current.port === state.port) rmSync(statePath);
      } catch {
        // Already gone.
      }
    },
  };
}

function send(response: ServerResponse, status: number, value: unknown) {
  const body = JSON.stringify(value);
  response.writeHead(status, { "content-type": "application/json; charset=utf-8", "content-length": Buffer.byteLength(body) });
  response.end(body);
}

async function readBody(request: IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of request) {
    size += (chunk as Buffer).length;
    if (size > MAX_BODY) throw new ApiError("invalid_input", "Request body is too large.");
    chunks.push(chunk as Buffer);
  }
  const text = Buffer.concat(chunks).toString("utf8").trim();
  if (!text) return {};
  try {
    return JSON.parse(text);
  } catch {
    throw new ApiError("invalid_input", "The request body is not valid JSON.");
  }
}

export type { Server };
