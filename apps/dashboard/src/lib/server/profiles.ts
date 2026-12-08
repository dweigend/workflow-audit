import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { parseContract, type PolicyProfile } from "@workflow-audit/contracts";

function parseProfile(toml: string): PolicyProfile {
  return parseContract("PolicyProfile", Bun.TOML.parse(toml));
}

/**
 * Policy profiles from the repository default plus `<overlay>/profiles/*.toml`.
 * Overlay files load in name order and replace a default with the same id and version.
 * An invalid overlay file is skipped with a warning so the dashboard still renders.
 */
export function loadProfiles(overlayDir: string | null, defaultToml: string): PolicyProfile[] {
  const byKey = new Map<string, PolicyProfile>();
  const add = (profile: PolicyProfile) => byKey.set(`${profile.profileId}\u0000${profile.profileVersion}`, profile);
  add(parseProfile(defaultToml));
  if (!overlayDir) return [...byKey.values()];
  const dir = join(overlayDir, "profiles");
  let names: string[];
  try {
    names = readdirSync(dir).filter((name) => name.endsWith(".toml")).sort();
  } catch {
    return [...byKey.values()];
  }
  for (const name of names) {
    try {
      add(parseProfile(readFileSync(join(dir, name), "utf8")));
    } catch (error) {
      console.warn(`skipping overlay profile ${name}: ${error instanceof Error ? error.message : "invalid"}`);
    }
  }
  return [...byKey.values()];
}
