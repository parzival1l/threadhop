import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { DatabaseSync } from "node:sqlite";
import type { SourceAdapter } from "../../src/history/model.js";
import { claudeAdapter } from "../../src/sources/claude.js";
import { codexAdapter } from "../../src/sources/codex.js";
import { opencodeAdapter } from "../../src/sources/opencode.js";
import { piAdapter } from "../../src/sources/pi.js";

const fixtures = fileURLToPath(new URL("../fixtures/", import.meta.url));

export interface HistoryHome {
  readonly root: string;
  readonly claude: string;
  readonly codex: string;
  readonly opencode: string;
  readonly pi: string;
  readonly adapters: SourceAdapter[];
  cleanup(): void;
}

/** Copies every fixture into each agent's layout under a temporary directory. */
export function makeHistoryHome(): HistoryHome {
  const root = mkdtempSync(join(tmpdir(), "threadhop-history-"));
  const claude = join(root, "claude");
  const codex = join(root, "codex");
  const opencode = join(root, "opencode");
  const pi = join(root, "pi");
  mkdirSync(join(claude, "projects", "-home-dev-demo"), { recursive: true });
  cpSync(join(fixtures, "claude-session.jsonl"), join(claude, "projects", "-home-dev-demo", "demo-session.jsonl"));
  cpSync(join(fixtures, "codex"), join(codex, "sessions", "2026", "11", "02"), { recursive: true });
  mkdirSync(opencode, { recursive: true });
  const db = new DatabaseSync(join(opencode, "opencode.db"));
  db.exec(readFileSync(join(fixtures, "opencode", "build-db.sql"), "utf8"));
  db.close();
  cpSync(join(fixtures, "opencode", "storage"), join(opencode, "storage"), { recursive: true });
  cpSync(join(fixtures, "pi"), join(pi, "--Users-dev-projects-acme-api--"), { recursive: true });
  return {
    root, claude, codex, opencode, pi,
    adapters: [claudeAdapter(claude), codexAdapter(codex), opencodeAdapter(opencode), piAdapter(pi)],
    cleanup: () => rmSync(root, { recursive: true, force: true }),
  };
}
