import { join } from "node:path";

type Env = Record<string, string | undefined>;

/**
 * Resolve the runtime data directory: `--data-dir`, then `WORKFLOW_AUDIT_DATA_DIR`,
 * then `${XDG_DATA_HOME:-$HOME/.local/share}/workflow-audit/` (docs/STORE_SCHEMA.md).
 */
export function resolveDataDir(argv: readonly string[], env: Env): string | null {
  const flag = argv.findIndex((arg) => arg === "--data-dir" || arg.startsWith("--data-dir="));
  if (flag >= 0) {
    const arg = argv[flag]!;
    const value = arg.includes("=") ? arg.slice(arg.indexOf("=") + 1) : argv[flag + 1];
    if (value) return value;
  }
  if (env.WORKFLOW_AUDIT_DATA_DIR) return env.WORKFLOW_AUDIT_DATA_DIR;
  const base = env.XDG_DATA_HOME || (env.HOME ? join(env.HOME, ".local", "share") : null);
  return base ? join(base, "workflow-audit") : null;
}

/**
 * Build a harness deep link from `WORKFLOW_AUDIT_DEEP_LINK_TEMPLATE`, e.g.
 * `example-harness://thread/{threadId}`. Script URLs are rejected.
 */
export function deepLinkFor(threadId: string, env: Env): string | null {
  const template = env.WORKFLOW_AUDIT_DEEP_LINK_TEMPLATE;
  if (!template || !template.includes("{threadId}")) return null;
  const link = template.replaceAll("{threadId}", encodeURIComponent(threadId));
  const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(link)?.[1]?.toLowerCase();
  if (!scheme || ["javascript", "data", "vbscript"].includes(scheme)) return null;
  return link;
}
