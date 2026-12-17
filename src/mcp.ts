import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { CallToolRequestSchema, ListToolsRequestSchema } from "@modelcontextprotocol/sdk/types.js";
import { ApiError, OPERATIONS, type OperationName, VERSION } from "./api/contract.js";
import { inputJsonSchema, outputJsonSchema } from "./api/openapi.js";
import { render } from "./api/render.js";
import type { HistoryClient } from "./client.js";

const INSTRUCTIONS = `ThreadHop indexes past coding-agent sessions on this machine (Claude Code, Codex, OpenCode, Pi), including ones started in a terminal.
Use search to find where something was discussed, then read_session with the hit's session key (and its exchange number as from/to) to read the context.
read_session returns the whole session unless you pass last or from/to; check exchangeCount first and read only what you need.
Only add bookmarks when the person asks you to remember or mark something.`;

const READ_ONLY = new Set<OperationName>(["list_sessions", "search", "read_session", "session_lineage", "list_bookmarks"]);

/** Builds the MCP server. Every tool forwards to the daemon through `client`. */
export function createMcpServer(client: HistoryClient): Server {
  const server = new Server({ name: "threadhop", version: VERSION }, { capabilities: { tools: {} }, instructions: INSTRUCTIONS });
  const tools = (Object.entries(OPERATIONS) as [OperationName, (typeof OPERATIONS)[OperationName]][])
    .filter(([, operation]) => operation.mcp);

  server.setRequestHandler(ListToolsRequestSchema, () => ({
    tools: tools.map(([name, operation]) => ({
      name,
      description: operation.summary,
      inputSchema: inputJsonSchema(operation.input as never) as { type: "object" },
      outputSchema: outputJsonSchema(operation.output as never) as { type: "object" },
      annotations: { readOnlyHint: READ_ONLY.has(name), openWorldHint: false },
    })),
  }));

  server.setRequestHandler(CallToolRequestSchema, async (request) => {
    const name = request.params.name as OperationName;
    if (!tools.some(([tool]) => tool === name)) {
      return { isError: true, content: [{ type: "text" as const, text: `Unknown tool: ${request.params.name}` }] };
    }
    try {
      const result = await client.call(name, request.params.arguments ?? {});
      return {
        content: [{ type: "text" as const, text: render(name, result) }],
        structuredContent: result as unknown as Record<string, unknown>,
      };
    } catch (error) {
      const message = error instanceof ApiError ? `${error.code}: ${error.message}` : error instanceof Error ? error.message : String(error);
      return { isError: true, content: [{ type: "text" as const, text: message }] };
    }
  });
  return server;
}

export async function runMcpStdio(client: HistoryClient): Promise<void> {
  await createMcpServer(client).connect(new StdioServerTransport());
}
