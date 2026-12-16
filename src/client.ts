import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { ApiError, type ErrorCode, type OperationName, type OperationResults, VERSION } from "./api/contract.js";
import { daemonStatePath, threadhopHome } from "./app.js";
import type { DaemonState } from "./daemon.js";

/** A thin client over the daemon's HTTP API. The CLI and the MCP server use it; a UI can do the same. */
export interface HistoryClient {
  call<N extends OperationName>(name: N, input?: unknown): Promise<OperationResults[N]>;
}

function readState(home: string): DaemonState | undefined {
  try {
    return JSON.parse(readFileSync(daemonStatePath(home), "utf8")) as DaemonState;
  } catch {
    return undefined;
  }
}

async function healthy(state: DaemonState): Promise<boolean> {
  try {
    const response = await fetch(`http://127.0.0.1:${state.port}/health`, { signal: AbortSignal.timeout(1000) });
    const body = await response.json() as { version?: string; pid?: number };
    return response.ok && body.pid === state.pid && body.version === VERSION;
  } catch {
    return false;
  }
}

export function httpClient(state: DaemonState): HistoryClient {
  return {
    async call(name, input = {}) {
      const response = await fetch(`http://127.0.0.1:${state.port}/v1/${name}`, {
        method: "POST",
        headers: { authorization: `Bearer ${state.token}`, "content-type": "application/json" },
        body: JSON.stringify(input),
      });
      const body = await response.json() as { error?: { code: ErrorCode; message: string } };
      if (!response.ok) throw new ApiError(body.error?.code ?? "internal", body.error?.message ?? `HTTP ${response.status}`);
      return body as never;
    },
  };
}

/**
 * Connects to the running daemon, starting one in the background if none answers.
 * The daemon keeps running after this process exits, so later calls are fast.
 */
export async function connect(home = threadhopHome()): Promise<HistoryClient> {
  const existing = readState(home);
  if (existing && await healthy(existing)) return httpClient(existing);

  const cli = fileURLToPath(new URL("./cli.js", import.meta.url));
  const child = spawn(process.execPath, [cli, "daemon"], {
    detached: true,
    stdio: "ignore",
    env: { ...process.env, THREADHOP_HOME: home },
  });
  child.unref();
  for (let attempt = 0; attempt < 100; attempt++) {
    await new Promise((resolve) => setTimeout(resolve, 100));
    const state = readState(home);
    if (state && state.pid === child.pid && await healthy(state)) return httpClient(state);
  }
  throw new ApiError("internal", `The ThreadHop daemon did not start. Run \`threadhop-next daemon\` to see why.`);
}
