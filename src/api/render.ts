import type {
  Bookmark, LineageNode, ListBookmarksResult, ListSessionsResult, OperationName, OperationResults, ReadMessageResult,
  ReadSessionResult, SearchResult, SessionSummary, StatusResult,
} from "./contract.js";

// Plain-text views of operation results, shared by the CLI and the MCP tools.
// Agents read these, so each line carries the reference needed for a follow-up call.

const day = (iso: string | null) => (iso ? iso.slice(0, 16).replace("T", " ") : "unknown date");

function sessionLine(session: SessionSummary): string {
  const flags = [
    session.relation,
    session.childCount ? `${session.childCount} child${session.childCount === 1 ? "" : "ren"}` : "",
    session.missing ? "source deleted" : "",
  ].filter(Boolean).join(", ");
  return `${session.key}  ${session.title ?? "(untitled)"}\n  ${day(session.updatedAt)} · ${session.exchangeCount} exchange${session.exchangeCount === 1 ? "" : "s"}${session.project ? ` · ${session.project}` : ""}${flags ? ` · ${flags}` : ""}`;
}

const more = (cursor: string | undefined) => (cursor ? `\n\nMore results: pass cursor "${cursor}".` : "");

function listSessions(result: ListSessionsResult): string {
  if (result.sessions.length === 0) return "No sessions found.";
  return result.sessions.map(sessionLine).join("\n") + more(result.nextCursor);
}

function search(result: SearchResult): string {
  if (result.hits.length === 0) return "No matches.";
  return result.hits.map((hit) => `${hit.ref}  (exchange ${hit.exchange}, ${hit.role}${hit.toolName ? ` ${hit.toolName}` : ""}, ${day(hit.timestamp)})\n  ${hit.session.title ?? hit.session.key}\n  ${hit.snippet}`)
    .join("\n\n") + more(result.nextCursor);
}

function readSession(result: ReadSessionResult): string {
  const { session } = result;
  const lines = [
    `# ${session.title ?? session.key}`,
    `${session.key} · ${session.exchangeCount} exchanges · revision ${result.revision}${session.project ? ` · ${session.project}` : ""}${session.parentKey ? ` · ${session.relation} of ${session.parentKey}` : ""}`,
  ];
  if (result.changedSinceRevision) lines.push("Note: this session changed since the revision you passed.");
  let printedOmitted = false;
  const printOmitted = () => {
    if (printedOmitted || result.omitted.count === 0) return;
    printedOmitted = true;
    const ranges = result.omitted.ranges.map((r) => (r.from === r.to ? `${r.from}` : `${r.from}–${r.to}`)).join(", ");
    lines.push("", `[${result.omitted.count} exchange${result.omitted.count === 1 ? "" : "s"} not shown: ${ranges}. Read them with from/to.]`);
    for (const preview of result.omitted.previews) lines.push(`  ${preview.index}. ${preview.prompt}`);
  };
  for (const [position, exchange] of result.exchanges.entries()) {
    // Skipped exchanges are listed where they fall: after the pinned first exchange, or at the end.
    const previous = result.exchanges[position - 1];
    if (previous && exchange.index > previous.index + 1) printOmitted();
    lines.push("", `## Exchange ${exchange.index}`);
    for (const message of exchange.messages) {
      const label = message.role === "tool"
        ? `Tool${message.isError ? " (failed)" : ""}`
        : message.role === "user" ? "User" : "Assistant";
      if (message.role === "tool") lines.push(`${label} [${message.ref}]: ${message.text}`);
      else lines.push(`${label} [${message.ref}]:`, message.text);
      if (message.truncated) {
        lines.push(`[cut at ${message.truncated.nextOffset} of ${message.truncated.totalChars} characters; read_message ref "${message.ref}" offset ${message.truncated.nextOffset}]`);
      }
    }
    if (exchange.hiddenMessages) {
      lines.push(`[${exchange.hiddenMessages} more message${exchange.hiddenMessages === 1 ? "" : "s"} in this exchange; read from ${exchange.index} to ${exchange.index} with a larger budget]`);
    }
  }
  printOmitted();
  if (result.next) lines.push("", `[budget reached; continue with from ${result.next.from}]`);
  return lines.join("\n");
}

function readMessage(result: ReadMessageResult): string {
  const tail = result.nextOffset !== undefined
    ? `\n\n[characters ${result.offset}–${result.nextOffset} of ${result.totalChars}; continue with offset ${result.nextOffset}]`
    : "";
  return `${result.text}${tail}`;
}

function lineage(result: OperationResults["session_lineage"]): string {
  const lines: string[] = [];
  if (result.unresolvedParent) lines.push(`${result.unresolvedParent} (not indexed)`);
  result.ancestors.forEach((ancestor, depth) => lines.push(`${"  ".repeat(depth)}${ancestor.key}  ${ancestor.title ?? ""}`));
  const depth = result.ancestors.length;
  lines.push(`${"  ".repeat(depth)}${result.session.key}  ${result.session.title ?? ""}  ← this session`);
  const walk = (nodes: readonly LineageNode[], level: number) => {
    for (const node of nodes) {
      lines.push(`${"  ".repeat(level)}${node.session.key}  ${node.session.title ?? ""}  (${node.session.relation ?? "child"})`);
      walk(node.children, level + 1);
    }
  };
  walk(result.children, depth + 1);
  return lines.join("\n");
}

function bookmark(item: Bookmark): string {
  return `#${item.id} ${item.ref}${item.exchange === null ? " (no longer indexed)" : ` (exchange ${item.exchange})`}\n  ${item.sessionTitle ?? item.sessionKey}${item.note ? `\n  Note: ${item.note}` : ""}\n  ${item.excerpt}`;
}

function listBookmarks(result: ListBookmarksResult): string {
  if (result.bookmarks.length === 0) return "No bookmarks.";
  return result.bookmarks.map(bookmark).join("\n\n") + more(result.nextCursor);
}

function status(result: StatusResult): string {
  const lines = [`ThreadHop ${result.version}`, `Index: ${result.indexPath}`, `Last scan: ${result.lastScanAt ?? "never"}`];
  for (const source of result.sources) {
    lines.push(`  ${source.source}: ${source.sessions} sessions, ${source.messages} messages${source.missing ? `, ${source.missing} with deleted sources` : ""}`);
  }
  lines.push(`Bookmarks: ${result.bookmarks}`);
  for (const error of result.errors) lines.push(`Error (${error.source}${error.locator ? ` ${error.locator}` : ""}): ${error.message}`);
  return lines.join("\n");
}

export function render<N extends OperationName>(name: N, result: OperationResults[N]): string {
  const value = result as OperationResults[OperationName];
  switch (name) {
    case "list_sessions": return listSessions(value as ListSessionsResult);
    case "search": return search(value as SearchResult);
    case "read_session": return readSession(value as ReadSessionResult);
    case "read_message": return readMessage(value as ReadMessageResult);
    case "session_lineage": return lineage(value as OperationResults["session_lineage"]);
    case "add_bookmark": return `Bookmarked:\n${bookmark(value as Bookmark)}`;
    case "list_bookmarks": return listBookmarks(value as ListBookmarksResult);
    case "remove_bookmark": return (value as { removed: boolean }).removed ? "Bookmark removed." : "No bookmark with that ID.";
    case "status": return status(value as StatusResult);
    default: return JSON.stringify(value, null, 2);
  }
}
