import defaultProfileToml from "../../../../../services/audit-engine/profiles/default.toml?raw";
import type { Dataset } from "#lib/types.ts";
import { resolveDataDir, resolveOverlayDir } from "./config";
import { fixtureDataset } from "./fixture-source";
import { loadProfiles } from "./profiles";
import { withSqliteDataset } from "./sqlite-source";

/**
 * Read from the local store for one request and close it afterwards, so every
 * request sees the latest `ingest.sqlite` and `audit.sqlite`. Falls back to fixtures.
 */
export async function withDataset<T>(read: (dataset: Dataset) => T): Promise<T> {
  const dataDir = resolveDataDir(process.argv, process.env);
  if (dataDir) {
    const profiles = typeof Bun === "undefined" ? [] : loadProfiles(resolveOverlayDir(process.argv, process.env), defaultProfileToml);
    const result = await withSqliteDataset(dataDir, profiles, read);
    if ("value" in result) return result.value;
    return read(fixtureDataset(result.reason));
  }
  return read(fixtureDataset("no data directory configured"));
}
