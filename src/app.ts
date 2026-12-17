import { homedir } from "node:os";
import { join } from "node:path";
import type { DatabaseSync } from "node:sqlite";
import { HistoryService } from "./api/service.js";
import type { SourceAdapter } from "./history/model.js";
import { openIndex } from "./index/db.js";
import { Indexer } from "./index/indexer.js";
import { claudeAdapter } from "./sources/claude.js";
import { codexAdapter } from "./sources/codex.js";
import { opencodeAdapter } from "./sources/opencode.js";
import { piAdapter } from "./sources/pi.js";

/** ThreadHop's own data directory. Kept apart from the legacy Python app's sessions.db. */
export const threadhopHome = () => process.env.THREADHOP_HOME ?? join(homedir(), ".config", "threadhop");
export const indexPath = (home = threadhopHome()) => join(home, "history.db");
export const daemonStatePath = (home = threadhopHome()) => join(home, "daemon.json");

export const defaultAdapters = (): SourceAdapter[] => [claudeAdapter(), codexAdapter(), opencodeAdapter(), piAdapter()];

export interface History {
  readonly db: DatabaseSync;
  readonly indexer: Indexer;
  readonly service: HistoryService;
  close(): void;
}

/** Opens the index and wires the indexer and service. The daemon owns one; tests make their own. */
export function openHistory(options: {
  path?: string;
  adapters?: readonly SourceAdapter[];
  freshnessMs?: number;
  onChange?: (keys: readonly string[]) => void;
  onBookmarksChange?: (ids: readonly number[]) => void;
} = {}): History {
  const path = options.path ?? indexPath();
  const db = openIndex(path);
  const indexer = new Indexer(db, options.adapters ?? defaultAdapters(), options.onChange);
  const service = new HistoryService(db, indexer, {
    indexPath: path,
    ...(options.freshnessMs !== undefined ? { freshnessMs: options.freshnessMs } : {}),
    ...(options.onBookmarksChange ? { onBookmarksChange: options.onBookmarksChange } : {}),
  });
  return { db, indexer, service, close: () => db.close() };
}
