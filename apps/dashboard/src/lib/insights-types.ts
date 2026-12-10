import type { boxplotBootstrapCI, wilsonCI } from "./stats";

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
type EvidenceLevel = "E1" | "E2";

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

const numericInsightMetrics = [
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

interface FunnelDataset {
  by: "model" | "project" | "skill";
  expectedRate: number | null;
  points: { label: string; n: number; observed: number; expected: number; observedRate: number; expectedRate: number; observedExpectedRatio: number | null }[];
}

interface Interval95 {
  low: number | null;
  high: number | null;
}

type ChainOutcome = "clean" | "closed_unclean" | "open";
type RoundSource = "marker" | "package_heuristic" | "parent_fallback";
type ContextClockSource = "direct_context" | "native_input_accounting";
type BandMetric = "failedRunsPer100" | "repeatErrorsPer100" | "duplicateFetchesPer100" | "fixEchoPer100";
type ExcludedFileClass = "lock" | "generated" | "assets" | "test" | "docs" | "config" | "external" | "migration";

export interface V3Insights {
  reviews: {
    coverage: {
      totalReviews: number; decidedReviews: number; unclearReviews: number; coverageRatio: number | null;
      markerReviews: number; markerShare: number | null;
    };
    staircase: {
      round: 1 | 2 | 3 | 4; label: ReviewRound; chainsReached: number; cumulativeClean: number;
      cumulativeCleanRate: number | null; ci95: Interval95;
    }[];
    outcomes: { totalChains: number; clean: number; closedUnclean: number; open: number };
    scopeCreep: {
      reviewer: string; chains: number; r2PlusReviews: number; newBlockersR2Plus: number;
      rate: number | null; sampleThreadIds: string[];
    }[];
    chains: {
      chainId: string; parentThreadId: string | null; reviewer: string; rounds: number; outcome: ChainOutcome;
      roundSource: RoundSource | null; hasScopeCreep: boolean; threadIds: string[]; latestAtMs: number;
    }[];
  };
  context: {
    sediment: {
      threadId: string; label: string; harness: string; model: string | null;
      snapshotTotalTokens: number | null; startupTokens: number | null; toolCarryTokens: number | null;
      conversationTokens: number | null; unattributedTokens: number | null; overAttributedTokens: number | null;
      compactions: number;
    }[];
    thresholdSimulation: {
      thresholdTokens: number; threadsOver: number; totalMeasuredThreads: number; shareOver: number | null; crossings: number;
    }[];
    withinThreadBands: {
      source: ContextClockSource; sessionsWithClock: number; coverageNote: string; exploratory: true;
      bands: (Record<BandMetric, number | null> & {
        label: string; lowerTokens: number; upperTokens: number | null; toolCalls: number;
      })[];
      contrasts: {
        boundaryTokens: number; metric: BandMetric; nPairs: number; earlierMean: number | null; laterMean: number | null;
        meanDelta: number | null; ci95Low: number | null; ci95High: number | null; placeboDelta: number | null; sparse: boolean;
      }[];
    }[];
  };
  worktrees: {
    bursts: {
      threadId: string; label: string; worktreeKey: string; branch: string | null; startMs: number; endMs: number;
      writes: number; files: string[]; concurrentOverlap: boolean; sameFileCollision: boolean;
    }[];
    collisions: { relPath: string; worktreeKey: string; startMs: number; endMs: number; threadIds: string[] }[];
    alarms: {
      readOnlyCount: number; readOnlyRate: number | null; readOnlyCi95: Interval95; readOnlyThreadIds: string[];
      openZombieCount: number; openZombieOldestHours: number | null; openZombieThreadIds: string[]; collisionCount: number;
    };
  };
  files: {
    summary: {
      eligibleSessions: number; concentratedGrowthCount: number; repeatedGrowthCount: number;
      repeatedWithFixEchoCount: number; unmeasuredCount: number; excludedWritesByClass: Record<ExcludedFileClass, number>;
    };
    hotspots: {
      relPath: string; repoKey: string; workUnits: number; fixingWorkUnits: number; fixShare: number | null;
      fixEchoCount: number; followUpFix48hRate: number | null; maxDepth: number; grossLoc: number | null;
      netLoc: number | null; thirdPlusGrowthLoc: number | null;
      category: "fix_magnet" | "busy_feature" | "concentrated" | "normal"; threadIds: string[];
    }[];
    coupling: {
      fileA: string; fileB: string; sharedUnits: number; confidence: number; jaccard: number; duringFixShare: number;
      kind: "during_fix" | "expected" | "hidden";
    }[];
  };
  comparisons: {
    drivers: { xMetric: NumericInsightMetric; yMetric: NumericInsightMetric; rho: number; n: number }[];
    models: {
      model: string; threads: number; medianCarryPer100Loc: number | null; medianReworkRatio: number | null;
      cleanRate: number | null; cleanCi95: Interval95; medianPeakContext: number | null;
    }[];
    e4: {
      active: boolean; sourcePathPresent: boolean;
      arms: {
        arm: "max_2_rounds" | "baseline"; chains: number; cleanRate: number | null; medianRounds: number | null;
        postReviewLocMedian: number | null;
      }[];
    };
  };
}

export interface InsightsData {
  source: { kind: "sqlite" } | { kind: "fixture"; reason: string };
  filters: InsightFilters;
  windowStartMs: number | null;
  windowEndMs: number;
  v3: V3Insights;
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

interface EvidenceRef {
  spanId: string;
  threadId: string;
}

interface SliceStep extends EvidenceRef {
  atMs: number;
  kind: string;
  tool: string | null;
  files: string[];
  moreCount: number;
  inDependencySlice: boolean;
}

export interface FlythroughData {
  localSidecar: boolean;
  items: (EvidenceRef & {
    id: number; role: string; tsMs: number; kind: string; title: string | null;
    excerpt: string; diffText: string | null; hasDiff: boolean;
  })[];
}

export interface ForensicsData extends ThreadLabel {
  source: InsightsData["source"];
  flythrough: FlythroughData;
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
