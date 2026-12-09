import type { boxplotBootstrapCI, funnelCurves, wilsonCI } from "./stats";

export const insightWindows = ["7d", "30d", "90d", "all"] as const;
export type InsightWindow = typeof insightWindows[number];
export interface InsightFilters {
  window: InsightWindow;
  project: string | null;
  harness: string | null;
  model: string | null;
}

export type Boxplot = ReturnType<typeof boxplotBootstrapCI>;
export type Rate = ReturnType<typeof wilsonCI>;
export type WorktreeClass = "justified_concurrent_write" | "single_writer_overhead" | "read_only_worktree";
export type ReviewRound = "R1" | "R2" | "R3" | "R4+";
export type EvidenceLevel = "E1" | "E2";

export interface ThreadLabel {
  threadId: string;
  title: string;
  projectName: string | null;
  harness: string;
  model: string | null;
}

export interface ContextSeries extends ThreadLabel {
  sourceThreadId: string;
  callUnit: "native_call" | "t3_turn";
  points: { call: number; atMs: number; contextTotalTokens: number; spanId: string }[];
  compactionTimestampsMs: number[];
  thresholdCrossingsMs: number[];
}

export interface ThreadParameters {
  threadId: string;
  carryCostTokens: number;
  peakContextTokens: number | null;
  grossLoc: number | null;
  netLoc: number | null;
  reworkLoc: number | null;
  reworkRatio: number | null;
  touchedFiles: number;
  toolCalls: number;
  errorRetries: number;
  duplicateFetches: number;
  compactions: number;
  reviewRounds: number;
  durationMs: number;
  harness: string;
  model: string | null;
  projectName: string | null;
  worktreeClass: WorktreeClass | null;
  role: string;
}

export const numericInsightMetrics = [
  "carryCostTokens", "peakContextTokens", "grossLoc", "netLoc", "reworkLoc", "reworkRatio", "touchedFiles",
  "toolCalls", "errorRetries", "duplicateFetches", "compactions", "reviewRounds", "durationMs",
] as const satisfies readonly (keyof ThreadParameters)[];
export type NumericInsightMetric = typeof numericInsightMetrics[number];

export interface GitLane {
  repoKey: string;
  laneId: string;
  threadId: string | null;
  projectName: string | null;
  branch: string | null;
  baseSha: string | null;
  headSha: string | null;
  createdAtMs: number | null;
  mergedAtMs: number | null;
  branchDeletedAtMs: number | null;
  worktreeRemovedAtMs: number | null;
  status: string;
  commitCount: number;
  netLoc: number | null;
}

export interface WorktreeLane extends ThreadLabel {
  branch: string | null;
  worktreeStrategy: string | null;
  worktreeTrigger: string | null;
  startedAtMs: number;
  endedAtMs: number | null;
  /** Last observed thread activity; the bar end when the thread was never archived. */
  lastActivityMs: number;
  writes: number;
  /** `(workspaceRootHash ?? projectKey, branch)`; null when the branch is unknown. */
  worktreeKey: string | null;
  /** Writes by all threads sharing this worktree key, not only this thread. */
  worktreeWrites: number | null;
  classification: WorktreeClass;
}

export interface FunnelDataset {
  by: "model" | "project" | "skill";
  expectedRate: number | null;
  points: { label: string; n: number; observed: number; expected: number; observedRate: number; expectedRate: number; observedExpectedRatio: number | null }[];
  curves: ReturnType<typeof funnelCurves>;
}

export interface InsightsData {
  source: { kind: "sqlite" } | { kind: "fixture"; reason: string };
  filters: InsightFilters;
  windowStartMs: number | null;
  windowEndMs: number;
  v1ReviewImpact: {
    reviewers: {
      reviewerModel: string; netLoc: Boxplot; pctGrew: Rate; pctShrank: Rate; pctUnchanged: Rate;
      evidenceLevel: "E1"; sampleThreadIds: string[];
    }[];
    rounds: { reviewerModel: string; round: ReviewRound; score: Boxplot; cleanRate: Rate; otherReviews: number; evidenceLevel: "E1" }[];
  };
  v2ContextPareto: {
    thresholdTokens: number;
    groups: { harness: string; role: string; peak: Boxplot; final: Boxplot; overThreshold: Rate; evidenceLevel: "E1" }[];
    sawtooth: ContextSeries[];
    pareto: (ThreadLabel & {
      carryCostTokens: number; totalTokens: number; reworkRatio: number | null; netLocPer100k: number | null;
      frictionScore: number; frontier: boolean;
    })[];
  };
  v3WorktreeLanes: {
    gitLanes: GitLane[];
    worktreeLanes: WorktreeLane[];
    /** Unit: threads in a worktree. */
    readOnlyRate: Rate;
    concurrentWriteRate: Rate;
    /** Unit: distinct (workspace, branch) worktrees; read-only only when no thread on it wrote. */
    readOnlyWorktreeRate: Rate;
  };
  v4Explorer: {
    records: ThreadParameters[];
    metrics: typeof numericInsightMetrics;
    spearman: { n: number; rho: number | null }[][];
    funnels: FunnelDataset[];
    funnelBasis: string;
    /** Threads in the cohort before the newest-first explorer cap. */
    cohortThreads: number;
  };
}

export interface EvidenceRef {
  spanId: string;
  threadId: string;
}

export interface SliceStep extends EvidenceRef {
  atMs: number;
  kind: string;
  tool: string | null;
  files: string[];
  moreCount: number;
  inDependencySlice: boolean;
}

export interface ForensicsData extends ThreadLabel {
  source: InsightsData["source"];
  linkedThreads: (ThreadLabel & { relation: "session" | "parent" | "child" })[];
  context: ContextSeries;
  topCarryCostSpans: (EvidenceRef & { tool: string | null; atMs: number; resultTokensEst: number; remainingLlmTurns: number; carryCostTokens: number })[];
  episodes: {
    mode: string;
    primaryFile: string | null;
    primaryTool: string | null;
    causeDomain: string;
    evidenceLevel: EvidenceLevel;
    evidenceRefs: EvidenceRef[];
    backwardSlice: SliceStep[];
  }[];
}
