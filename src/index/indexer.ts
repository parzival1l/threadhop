import type { DatabaseSync } from "node:sqlite";
import { type NormalizedSession, type SourceAdapter, type SourceUnit, sessionKey } from "../history/model.js";
import { transaction } from "./db.js";

export interface ScanReport {
  readonly units: number;
  readonly indexed: number;
  readonly failed: number;
  readonly missing: number;
  /** Keys of sessions whose content changed during this scan. */
  readonly changed: readonly string[];
  readonly errors: readonly { source: string; locator?: string; message: string }[];
}

const yieldToEventLoop = () => new Promise<void>((resolve) => setImmediate(resolve));

/**
 * Keeps the index in step with the sources. Only units whose fingerprint changed
 * are re-read, and each is replaced in one transaction. Sessions whose source
 * disappeared stay searchable and are marked missing: agents such as Claude Code
 * delete old transcripts, and keeping that history is part of the point.
 */
export class Indexer {
  private running: Promise<ScanReport> | undefined;
  lastScanAt: number | undefined;

  constructor(
    private readonly db: DatabaseSync,
    private readonly adapters: readonly SourceAdapter[],
    private readonly onChange?: (keys: readonly string[]) => void,
  ) {}

  /** Starts a scan, or joins the one already running. */
  scan(): Promise<ScanReport> {
    this.running ??= this.runScan().finally(() => {
      this.running = undefined;
      this.lastScanAt = Date.now();
    });
    return this.running;
  }

  /** Scans only when the last scan is older than `maxAgeMs`, so reads see recent writes cheaply. */
  async ensureFresh(maxAgeMs: number): Promise<void> {
    if (this.running) {
      await this.running;
      return;
    }
    if (this.lastScanAt === undefined || Date.now() - this.lastScanAt > maxAgeMs) await this.scan();
  }

  private async runScan(): Promise<ScanReport> {
    const known = new Map<string, { fingerprint: string; missing: number }>();
    for (const row of this.db.prepare("SELECT locator, fingerprint, missing FROM units").all()) {
      known.set(String(row.locator), { fingerprint: String(row.fingerprint), missing: Number(row.missing) });
    }
    const errors: { source: string; locator?: string; message: string }[] = [];
    const changed: string[] = [];
    let units = 0;
    let indexed = 0;
    let failed = 0;
    let missing = 0;

    for (const adapter of this.adapters) {
      let discovered: readonly SourceUnit[];
      try {
        discovered = await adapter.discover();
      } catch (error) {
        // Leave this source's existing rows alone; a locked database is not a deletion.
        errors.push({ source: adapter.name, message: errorMessage(error) });
        continue;
      }
      units += discovered.length;
      const seen = new Set<string>();
      for (const unit of discovered) {
        seen.add(unit.locator);
        const previous = known.get(unit.locator);
        if (previous && previous.fingerprint === unit.fingerprint && previous.missing === 0) continue;
        try {
          const sessions = await adapter.load(unit);
          changed.push(...this.replaceUnit(unit, sessions));
          indexed++;
        } catch (error) {
          failed++;
          errors.push({ source: adapter.name, locator: unit.locator, message: errorMessage(error) });
          this.db.prepare(`INSERT INTO units(locator, source, fingerprint, indexed_at, error) VALUES (?, ?, '', ?, ?)
            ON CONFLICT(locator) DO UPDATE SET error = excluded.error`).run(unit.locator, unit.source, now(), errorMessage(error));
        }
        await yieldToEventLoop();
      }
      for (const [locator, state] of known) {
        if (state.missing || seen.has(locator)) continue;
        const row = this.db.prepare("SELECT source FROM units WHERE locator = ?").get(locator);
        if (row?.source !== adapter.name) continue;
        this.db.prepare("UPDATE units SET missing = 1 WHERE locator = ?").run(locator);
        missing++;
      }
    }
    if (changed.length > 0) this.onChange?.(changed);
    return { units, indexed, failed, missing, changed, errors };
  }

  /** Replaces every session that came from `unit` with `sessions`, keeping revisions increasing. */
  private replaceUnit(unit: SourceUnit, sessions: readonly NormalizedSession[]): string[] {
    return transaction(this.db, () => {
      const revisions = new Map<string, number>();
      for (const row of this.db.prepare("SELECT key, revision FROM sessions WHERE locator = ?").all(unit.locator)) {
        revisions.set(String(row.key), Number(row.revision));
      }
      this.db.prepare(`INSERT INTO units(locator, source, fingerprint, indexed_at, missing, error) VALUES (?, ?, ?, ?, 0, NULL)
        ON CONFLICT(locator) DO UPDATE SET fingerprint = excluded.fingerprint, indexed_at = excluded.indexed_at,
        missing = 0, error = NULL`).run(unit.locator, unit.source, unit.fingerprint, now());
      this.db.prepare("DELETE FROM sessions WHERE locator = ?").run(unit.locator);

      const insertSession = this.db.prepare(`INSERT OR REPLACE INTO sessions(key, source, native_id, locator, project,
        title, created_at, updated_at, parent_key, relation, message_count, exchange_count, revision)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`);
      const insertMessage = this.db.prepare(`INSERT INTO messages(session_key, seq, native_id, role, exchange, tool_name,
        is_error, timestamp, text) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`);
      const keys: string[] = [];
      for (const session of sessions) {
        const key = sessionKey(session.source, session.nativeId);
        const existing = revisions.get(key)
          ?? Number(this.db.prepare("SELECT revision FROM sessions WHERE key = ?").get(key)?.revision ?? 0);
        // A key seen from another unit (for example a resumed transcript) moves to this one.
        this.db.prepare("DELETE FROM sessions WHERE key = ?").run(key);
        let exchange = 0;
        const usedIds = new Set<string>();
        const rows = session.messages.map((message) => {
          if (message.role === "user") exchange++;
          let nativeId = message.nativeId;
          for (let n = 2; usedIds.has(nativeId); n++) nativeId = `${message.nativeId}~${n}`;
          usedIds.add(nativeId);
          return { ...message, nativeId, exchange };
        });
        insertSession.run(key, session.source, session.nativeId, unit.locator, session.project ?? null,
          session.title ?? null, session.createdAt ?? null, session.updatedAt ?? null, session.parentKey ?? null,
          session.relation ?? null, rows.length, exchange, existing + 1);
        for (const [seq, row] of rows.entries()) {
          insertMessage.run(key, seq, row.nativeId, row.role, row.exchange, row.toolName ?? null, row.isError ? 1 : 0,
            row.timestamp ?? null, row.text);
        }
        keys.push(key);
      }
      return [...new Set([...keys, ...revisions.keys()])];
    });
  }
}

const now = () => new Date().toISOString();
const errorMessage = (error: unknown) => (error instanceof Error ? error.message : String(error));
