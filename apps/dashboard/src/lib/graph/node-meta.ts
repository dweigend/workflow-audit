import type { CheckResult, GraphNode } from "@workflow-audit/contracts";

export type Status = "ok" | "warn" | "crit" | "neutral";

/** A glyph per node kind so identity never relies on color alone. */
const glyphs: Record<GraphNode["kind"], string> = {
  user: "▷",
  llm: "◆",
  tool: "■",
  skill_load: "▣",
  verify_gate: "◇",
  loop_cluster: "↻",
  orchestrator: "◎",
  delegate: "○",
  council_seat: "⬡",
  handoff: "⇢",
  context_transfer: "⇄",
  review_interview: "?",
  trigger: "▶",
  decision: "◈",
  gotcha: "!",
};

export function kindGlyph(kind: GraphNode["kind"]): string {
  return glyphs[kind];
}

export function kindLabel(kind: GraphNode["kind"]): string {
  return kind.replaceAll("_", " ");
}

export function checkStatus(result: CheckResult | undefined): Status {
  if (result === "passed") return "ok";
  if (result === "failed") return "crit";
  if (result === "skipped") return "warn";
  return "neutral";
}

/** Map review verdicts onto status; unknown outcomes stay neutral. */
export function verdictStatus(verdict: string | undefined): Status {
  if (!verdict) return "neutral";
  if (verdict === "CLEAN") return "ok";
  if (verdict === "LOCAL FIXES") return "warn";
  if (verdict === "STOP") return "crit";
  return "neutral";
}

export const statusMark: Record<Status, string> = { ok: "✓", warn: "▲", crit: "✕", neutral: "•" };

/** A short status for a node, or null when the kind carries none. */
export function nodeStatus(node: GraphNode): { status: Status; text: string } | null {
  if (node.kind === "verify_gate") return { status: checkStatus(node.result), text: node.result ?? "unknown" };
  if (node.kind === "council_seat") return { status: verdictStatus(node.verdict), text: node.verdict };
  if (node.kind === "review_interview") return { status: "warn", text: "decision" };
  return null;
}

export function shortSha(sha: string): string {
  return sha.slice(0, 8);
}
