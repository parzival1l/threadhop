import { JSONSchema, type Schema } from "effect";
import { OPERATIONS, VERSION } from "./contract.js";

type Json = Record<string, unknown>;

/** JSON Schema for an operation's input, with $defs inlined so MCP clients need not resolve references. */
export function inputJsonSchema(schema: Schema.Schema<unknown, unknown, never>): Json {
  const document = JSONSchema.make(schema) as unknown as Json;
  const defs = (document.$defs ?? {}) as Record<string, Json>;
  const inline = (value: unknown): unknown => {
    if (Array.isArray(value)) return value.map(inline);
    if (!value || typeof value !== "object") return value;
    const record = value as Json;
    const out: Json = {};
    const ref = typeof record.$ref === "string" ? defs[record.$ref.replace("#/$defs/", "")] : undefined;
    for (const [key, field] of Object.entries({ ...(ref ? inline(ref) as Json : {}), ...record })) {
      if (key === "$ref" || key === "$defs" || key === "$schema" || key === "title") continue;
      out[key] = inline(field);
    }
    return out;
  };
  return inline(document) as Json;
}

/** The daemon's HTTP API. Every operation is POST /v1/<name> with a JSON body and a bearer token. */
export function openApiDocument(): Json {
  const paths: Json = {};
  for (const [name, operation] of Object.entries(OPERATIONS)) {
    paths[`/v1/${name}`] = {
      post: {
        operationId: name,
        summary: operation.summary,
        requestBody: { required: false, content: { "application/json": { schema: inputJsonSchema(operation.input as never) } } },
        responses: {
          200: { description: "Result. Response shapes are defined in src/api/contract.ts.", content: { "application/json": { schema: { type: "object" } } } },
          400: { $ref: "#/components/responses/Error" },
          401: { $ref: "#/components/responses/Error" },
          404: { $ref: "#/components/responses/Error" },
          409: { $ref: "#/components/responses/Error" },
        },
      },
    };
  }
  paths["/v1/events"] = {
    get: {
      operationId: "events",
      summary: "Server-sent events. `sessions_changed` carries {keys} after a scan indexes new content.",
      responses: { 200: { description: "text/event-stream" } },
    },
  };
  return {
    openapi: "3.1.0",
    info: { title: "ThreadHop history daemon", version: VERSION },
    servers: [{ url: "http://127.0.0.1:{port}", variables: { port: { default: "0" } } }],
    security: [{ bearer: [] }],
    paths,
    components: {
      securitySchemes: { bearer: { type: "http", scheme: "bearer" } },
      responses: {
        Error: {
          description: "Error",
          content: {
            "application/json": {
              schema: {
                type: "object",
                properties: {
                  error: {
                    type: "object",
                    properties: {
                      code: { enum: ["invalid_input", "not_found", "ambiguous", "unauthorized", "internal"] },
                      message: { type: "string" },
                    },
                  },
                },
              },
            },
          },
        },
      },
    },
  };
}
