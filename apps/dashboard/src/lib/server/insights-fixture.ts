import type {
  ContextSeries, ForensicsData, GitLane, InsightFilters, InsightsData, ThreadLabel, ThreadParameters, WorktreeLane,
} from "#lib/insights-types.ts";
import { boxplotBootstrapCI, wilsonCI } from "#lib/stats.ts";
import { contextThresholdTokens, type Review } from "./insights-source";

type Data = Pick<InsightsData, "v1ReviewImpact" | "v2ContextPareto" | "v3WorktreeLanes" | "v4Explorer">;
type Pareto = Data["v2ContextPareto"]["pareto"];

interface Projection {
  reviewImpact: (observations: (Review & { reviewerModel: string; netLoc: number | null })[]) => Data["v1ReviewImpact"];
  explorer: (records: ThreadParameters[], input: { record: ThreadParameters; skills: string[] }[]) => Data["v4Explorer"];
  laneView: (gitLanes: GitLane[], worktreeLanes: WorktreeLane[]) => Data["v3WorktreeLanes"];
  paretoFrontier: (points: Pareto) => Pareto;
}

const dayMs = 86_400_000;
const titles = ["Normalize import rows", "Review the index migration", "Prepare release notes",
  "Repair a flaky parser test", "Add a queue timeout", "Profile the cache"];
const projectNames = ["Example Queue", "Sample Ledger", "Demo Index"];
const models = ["example-model-a", "example-model-b", "example-model-c"];
const harnesses = ["codex", "claude_code", "antigravity"];
const skills = ["test-review", "release-check", "schema-design"];

function example(index: number, end: number) {
  const threadId = `example-thread-${index + 1}`;
  const atMs = end - (1 + index / 2) * dayMs;
  const item: ThreadLabel = { threadId, title: titles[index % titles.length]!,
    projectName: projectNames[Math.floor(index / 3) % projectNames.length]!, harness: harnesses[index % harnesses.length]!,
    model: models[Math.floor(index / 2) % models.length]! };
  const crest = 125_000 + 9000 * (index % 12);
  const values = [32_000, 63_000, crest - 40_000, crest, 48_000, crest - 23_000];
  const context: ContextSeries = { ...item, sourceThreadId: threadId, callUnit: "native_call",
    points: values.map((value, i) => ({ call: i + 1, atMs: atMs + i * 36_000, contextTotalTokens: value, spanId: `${threadId}-call-${i}` })),
    compactionTimestampsMs: [atMs + 135_000],
    thresholdCrossingsMs: values.flatMap((value, i) => value > contextThresholdTokens && (values[i - 1] ?? 0) <= contextThresholdTokens
      ? [atMs + i * 36_000] : []),
  };
  const grossLoc = 30 + index * 6;
  const reworkLoc = index % 4 === 0 ? 0 : (index % 7) * 5;
  const netLoc = (index % 5 - 2) * (index + 3);
  const record: ThreadParameters = {
    threadId, carryCostTokens: 240 + 320 * (index % 13) ** 2, peakContextTokens: crest, grossLoc, netLoc, reworkLoc,
    reworkRatio: reworkLoc / grossLoc, touchedFiles: 1 + index % 14, toolCalls: 7 + index % 19, errorRetries: index % 7 === 0 ? 2 : 0,
    duplicateFetches: index % 5 === 0 ? 1 : 0, compactions: 1, reviewRounds: 1 + index % 4, durationMs: 180_000 + index * 30_000,
    harness: item.harness, model: item.model, projectName: item.projectName, worktreeClass: null,
    role: ["main_root", "review", "implementation"][index % 3]!,
  };
  return { item, context, record, atMs, index };
}

export function fixtureInsights(filters: InsightFilters, start: number | null, end: number, project: Projection): Data {
  const examples = Array.from({ length: 42 }, (_, index) => example(index, end)).filter(({ item, atMs }) =>
    atMs >= (start ?? 0) && (!filters.model || filters.model === item.model) &&
    (!filters.harness || filters.harness === item.harness) && (!filters.project || filters.project === item.projectName));
  const groups = new Map<string, typeof examples>();
  for (const example of examples) {
    const key = `${example.record.harness}/${example.record.role}`;
    const entries = groups.get(key) ?? [];
    entries.push(example);
    groups.set(key, entries);
  }
  const worktreeLanes = examples.filter(({ index }) => index % 2 === 0).map(({ item, record, atMs, index }): WorktreeLane => {
    const classification = (["read_only_worktree", "justified_concurrent_write", "single_writer_overhead"] as const)[index / 2 % 3]!;
    record.worktreeClass = classification;
    return { ...item, classification, branch: `topic/example-${index + 1}`, worktreeStrategy: "worktree",
      worktreeTrigger: "delegation", startedAtMs: atMs, endedAtMs: index % 4 === 0 ? null : atMs + 210_000,
      lastActivityMs: atMs + 180_000, writes: classification === "read_only_worktree" ? 0 : 1 + index % 6,
      worktreeKey: `example-worktree-${index + 1}`, worktreeWrites: classification === "read_only_worktree" ? 0 : 1 + index % 6 };
  });
  const gitLanes = worktreeLanes.filter((lane) => lane.writes > 0).map((lane, index): GitLane => ({
    repoKey: `example-repo-${projectNames.indexOf(lane.projectName!) + 1}`, laneId: `example-lane-${index + 1}`,
    threadId: lane.threadId, projectName: lane.projectName, branch: lane.branch, baseSha: (index + 1).toString(16).padStart(40, "a"),
    headSha: (index + 2).toString(16).padStart(40, "b"), createdAtMs: lane.startedAtMs, mergedAtMs: lane.endedAtMs,
    branchDeletedAtMs: lane.endedAtMs ? lane.endedAtMs + 5000 : null, worktreeRemovedAtMs: lane.endedAtMs ? lane.endedAtMs + 10_000 : null,
    status: lane.endedAtMs === null ? "still_open" : "merged", commitCount: index % 5 + 1, netLoc: (index % 4 - 2) * 25,
  }));
  return {
    v1ReviewImpact: project.reviewImpact(examples.map(({ item, record, atMs, index }) => ({
      threadId: item.threadId, parentId: null, reviewerModel: item.model!, model: item.model, title: null, round: [1, 1, 1, 1, 2, 2, 3, 4][index % 8]!,
      verdict: index % 9 === 0 ? "other" : index % 4 < 2 ? "clean" : "blocker",
      score: index % 9 === 0 ? null : 6 + (index % 9) / 2, start: atMs, end: atMs + 60_000, netLoc: record.netLoc,
    }))),
    v2ContextPareto: {
      thresholdTokens: contextThresholdTokens,
      groups: [...groups.values()].map((entries) => {
        const peaks = entries.map(({ record }) => record.peakContextTokens!);
        return { harness: entries[0]!.record.harness, role: entries[0]!.record.role, peak: boxplotBootstrapCI(peaks),
          final: boxplotBootstrapCI(entries.map(({ context }) => context.points.at(-1)!.contextTotalTokens)),
          overThreshold: wilsonCI(peaks.filter((peak) => peak > contextThresholdTokens).length, peaks.length), evidenceLevel: "E1" };
      }),
      sawtooth: examples.slice(0, 12).map(({ context }) => context),
      pareto: project.paretoFrontier(examples.map(({ item, record, index }) => {
        const totalTokens = 55_000 + (index % 16) ** 2 * 8300;
        return { ...item, carryCostTokens: record.carryCostTokens, totalTokens, reworkRatio: record.reworkRatio,
          netLocPer100k: record.netLoc! * 100_000 / totalTokens,
          frictionScore: record.errorRetries + record.duplicateFetches + Number(record.reworkLoc! > 0), frontier: false };
      })),
    },
    v3WorktreeLanes: project.laneView(gitLanes, worktreeLanes),
    v4Explorer: project.explorer(examples.map(({ record }) => record),
      examples.map(({ record, index }) => ({ record, skills: [skills[index % skills.length]!] }))),
  };
}

export function fixtureForensics(threadId: string, end: number): Omit<ForensicsData, "source"> | null {
  const index = Number(/^example-thread-(\d+)$/.exec(threadId)?.[1]) - 1;
  if (!Number.isInteger(index) || index < 0 || index >= 42) return null;
  const { item, context, atMs } = example(index, end);
  const file = "src/example-parser.ts";
  const ref = (i: number) => ({ spanId: `${threadId}-step-${i}`, threadId });
  return { ...item, context, linkedThreads: [{ ...example((index + 1) % 42, end).item, relation: "child" }],
    topCarryCostSpans: [{ ...ref(1), atMs: atMs + 10_000, tool: "read_file", resultTokensEst: 1800,
      remainingLlmTurns: 3, carryCostTokens: 7200 }],
    episodes: [{ mode: "duplicate_fetch", primaryFile: file, primaryTool: "read_file", causeDomain: "unattributed",
      evidenceLevel: "E2", evidenceRefs: [ref(1), ref(4)],
      backwardSlice: ["user", "tool", "llm", "tool", "tool"].map((kind, i) => ({ ...ref(i), kind,
        atMs: atMs + i * 10_000, tool: kind === "tool" ? "read_file" : null, files: kind === "tool" ? [file] : [],
        moreCount: 0, inDependencySlice: true })) }],
  };
}
