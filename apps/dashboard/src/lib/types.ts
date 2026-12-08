import type {
  AuditFinding,
  GraphIR,
  NormalizedSpan,
  OrchestrationTree,
  PolicyProfile,
  ThreadSummary,
} from "@workflow-audit/contracts";

/** Where the BFF read its data from. Fixture mode is the public demo default. */
export type DataSourceInfo =
  | { kind: "sqlite"; runId: string }
  | { kind: "fixtures"; reason: string };

export type GraphKind = "single_thread" | "orchestration_tree";

/** One harness on one UTC day. Ratios use a 0–1 scale. */
export interface DailyHarnessMetrics {
  day: string;
  harness: string;
  totalTokens: number;
  inputTokens: number;
  cacheReadTokens: number;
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
  findings: AuditFinding[];
  profiles: PolicyProfile[];
  /** Graph nodes that belong to the requested thread inside a larger tree. */
  focusNodeIds: string[];
  deepLink: string | null;
}

export interface Dataset {
  source: DataSourceInfo;
  overview(): OverviewData;
  thread(threadId: string): Omit<ThreadDetail, "deepLink" | "source"> | null;
}
