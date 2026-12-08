import type { Dataset } from "#lib/types.ts";
import { resolveDataDir } from "./config";
import { fixtureDataset } from "./fixture-source";
import { sqliteDataset } from "./sqlite-source";

let cached: Promise<Dataset> | null = null;

/** Prefer the local read-only store and fall back to public fixtures. */
export function loadDataset(): Promise<Dataset> {
  cached ??= (async () => {
    const dataDir = resolveDataDir(process.argv, process.env);
    const store = dataDir ? await sqliteDataset(dataDir) : "no data directory configured";
    return typeof store === "string" ? fixtureDataset(store) : store;
  })();
  return cached;
}
