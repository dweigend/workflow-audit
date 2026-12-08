import { join } from "node:path";

type Env = Record<string, string | undefined>;

function flagValue(argv: readonly string[], name: string): string | null {
  const flag = argv.findIndex((arg) => arg === name || arg.startsWith(`${name}=`));
  if (flag < 0) return null;
  const arg = argv[flag]!;
  return (arg.includes("=") ? arg.slice(arg.indexOf("=") + 1) : argv[flag + 1]) || null;
}

function xdg(env: Env, variable: string, fallback: string[]): string | null {
  const base = env[variable] || (env.HOME ? join(env.HOME, ...fallback) : null);
  return base ? join(base, "workflow-audit") : null;
}

/**
 * Resolve the runtime data directory: `--data-dir`, then `WORKFLOW_AUDIT_DATA_DIR`,
 * then `${XDG_DATA_HOME:-$HOME/.local/share}/workflow-audit/` (docs/STORE_SCHEMA.md).
 */
export function resolveDataDir(argv: readonly string[], env: Env): string | null {
  return flagValue(argv, "--data-dir") ?? (env.WORKFLOW_AUDIT_DATA_DIR || xdg(env, "XDG_DATA_HOME", [".local", "share"]));
}

/**
 * Resolve the private overlay: `--overlay`, then `WORKFLOW_AUDIT_OVERLAY_DIR`,
 * then `${XDG_CONFIG_HOME:-$HOME/.config}/workflow-audit/` (docs/STORE_SCHEMA.md).
 */
export function resolveOverlayDir(argv: readonly string[], env: Env): string | null {
  return flagValue(argv, "--overlay") ?? (env.WORKFLOW_AUDIT_OVERLAY_DIR || xdg(env, "XDG_CONFIG_HOME", [".config"]));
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
