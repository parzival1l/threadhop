import { readdir, stat } from "node:fs/promises";
import { join } from "node:path";
import type { SourceName, SourceUnit } from "../history/model.js";

/** Recursively lists files under `root` accepted by `keep`. A missing root yields nothing. */
export async function walkFiles(root: string, keep: (path: string) => boolean, maxDepth = 6): Promise<string[]> {
  const found: string[] = [];
  const visit = async (dir: string, depth: number) => {
    let entries;
    try {
      entries = await readdir(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      const path = join(dir, entry.name);
      if (entry.isDirectory()) {
        if (depth < maxDepth) await visit(path, depth + 1);
      } else if (entry.isFile() && keep(path)) {
        found.push(path);
      }
    }
  };
  await visit(root, 0);
  return found;
}

/** Turns files into units fingerprinted by size and modification time. */
export async function fileUnits(source: SourceName, paths: readonly string[]): Promise<SourceUnit[]> {
  const units: SourceUnit[] = [];
  for (const path of paths) {
    try {
      const info = await stat(path);
      units.push({ source, locator: path, fingerprint: `${info.size}:${info.mtimeMs}` });
    } catch {
      // Deleted between listing and stat.
    }
  }
  return units;
}

/** Parses JSONL, skipping blank and malformed lines (a partially written last line is normal). */
export function parseJsonl(text: string): Array<{ line: number; value: Record<string, unknown> }> {
  const records: Array<{ line: number; value: Record<string, unknown> }> = [];
  for (const [index, line] of text.split("\n").entries()) {
    if (!line.trim()) continue;
    try {
      const value: unknown = JSON.parse(line);
      if (value && typeof value === "object" && !Array.isArray(value)) {
        records.push({ line: index + 1, value: value as Record<string, unknown> });
      }
    } catch {
      continue;
    }
  }
  return records;
}

export const str = (value: unknown): string | undefined => (typeof value === "string" && value ? value : undefined);
export const obj = (value: unknown): Record<string, unknown> | undefined =>
  value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
export const arr = (value: unknown): readonly unknown[] => (Array.isArray(value) ? value : []);
