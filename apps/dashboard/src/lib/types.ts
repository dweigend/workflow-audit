import type {
  AuditFinding,
  GraphIR,
  NormalizedSpan,
  OrchestrationTree,
  PolicyProfile,
  ThreadSummary,
} from "@workflow-audit/contracts";
import type { EventEvidence } from "./evidence";

/** Where the BFF read its data from. Fixture mode is the public demo default. */
export type DataSourceInfo =
  | { kind: "sqlite"; runId: string }
  | { kind: "fixtures"; reason: string };

export type GraphKind = "single_thread" | "orchestration_tree";

/** One harness on one UTC calendar day, summed from span start times. Ratios use a 0–1 scale. */
export interface DailyHarnessMetrics {
  day: string;
  harness: string;
  totalTokens: number;
  inputTokens: number;
  cacheReadTokens: number;
  /** Tokens of threads the audit run scored; the denominator for the waste share. */
  scoredTokens: number;
  wasteTokens: number;
}

export interface DailyCommits {
  day: string;
  integratedCommits: number;
}

/** Startup context measured for one harness, in estimated tokens. */
export interface StartupOverhead {
  harness: string;
  instructionTokens: number;
  skillTokens: number;
  mcpSchemaTokens: number;
  mcpToolCount: number;
  budgetTokens: number | null;
  /** The audit engine's budget verdict, passed through unchanged. */
  overBudget: boolean;
}

export interface ThreadRow {
  threadId: string;
  title: string;
  harness: string;
  startedAtMs: number;
  totalTokens: number;
  cacheReadTokens: number;
  wasteRatio: number;
  outlierScore: number;
  loopCount: number;
  findingCount: number;
  graphKind: GraphKind | null;
}

export interface OverviewData {
  source: DataSourceInfo;
  /** True when the daily series are generated demo values, not observed data. */
  syntheticSeries: boolean;
  /** Last UTC calendar day of the series (`YYYY-MM-DD`); windows end here. */
  endDay: string;
  harnesses: string[];
  daily: DailyHarnessMetrics[];
  commits: DailyCommits[];
  startup: StartupOverhead[];
  threads: ThreadRow[];
}

export interface ThreadDetail {
  source: DataSourceInfo;
  thread: ThreadSummary;
  graphKind: GraphKind;
  graph: GraphIR;
  tree: OrchestrationTree | null;
  spans: NormalizedSpan[];
  eventEvidence: EventEvidence[];
  findings: AuditFinding[];
  profiles: PolicyProfile[];
  /** Graph nodes that belong to the requested thread inside a larger tree. */
  focusNodeIds: string[];
  /** Compact Mermaid rendered on the server (store column or contract renderer). */
  mermaid: string;
  deepLink: string | null;
}

export interface Dataset {
  source: DataSourceInfo;
  overview(): OverviewData;
  thread(threadId: string): Omit<ThreadDetail, "deepLink" | "source"> | null;
}
