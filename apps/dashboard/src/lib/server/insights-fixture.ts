import type {
  ContextSeries, FlythroughData, ForensicsData, GitLane, InsightFilters, ThreadLabel, ThreadParameters, V3Insights, WorktreeLane,
} from "#lib/insights-types.ts";
import { boxplotBootstrapCI, wilsonCI } from "#lib/stats.ts";

const contextThresholdTokens = 150_000;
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

type FixturePlace = Pick<V3Insights["worktrees"]["bursts"][number], "threadId" | "label" | "worktreeKey" | "branch"> &
  { repoKey: string };
type FixtureWrite = [
  threadId: string, spanId: string, relPath: string, fileClass: string, startMs: number, endMs: number,
  added: number, deleted: number, depth: number, echoFromMs?: number,
];

function fixturePlace({ item, index }: ReturnType<typeof example>): FixturePlace {
  const repoKey = `example-repo-${projectNames.indexOf(item.projectName!) + 1}`;
  const branch = `topic/example-${Math.floor(index / 3) + 1}`;
  return { threadId: item.threadId, label: item.title, repoKey, branch, worktreeKey: `${repoKey}/${branch}` };
}

function fixtureWrites(entry: ReturnType<typeof example>): FixtureWrite[] {
  const { item: { threadId }, index, atMs, context } = entry;
  if (index % 6 === 0) return [];
  const paths = ["src/example-parser.ts", "src/example-reader.ts", "src/queue/example-store.ts"];
  const start = atMs + (index % 3) * dayMs / 2;
  const writes: FixtureWrite[] = paths.map((path, i) => [
    threadId, `${threadId}-write-${i}`, path, "prod", start + i * 10_000, start + i * 10_000 + 12_000, 28 - i * 6, i, 1,
  ]);
  if (index % 4 === 1) {
    for (let depth = 2; depth <= 4; depth++) {
      const point = context.points[depth - 1]!;
      const at = point.atMs + 4_000;
      writes.push([threadId, `${threadId}-band-${depth - 1}-3`, paths[0]!, "prod", at, at + 1000, 24, 2, depth, at - 36_000]);
    }
  }
  writes.push([threadId, `${threadId}-test`, "tests/example-parser.test.ts", "test", start + 35_000, start + 40_000, 12, 0, 1]);
  return writes;
}

function fixtureReviews(examples: ReturnType<typeof example>[], end: number) {
  return examples.map(({ item, index, atMs }) => {
    const chain = Math.floor(index / 4);
    const round = 1 + index % 4;
    const cleanRound = chain === 0 ? 5 : 1 + chain % 5;
    const verdict = round === cleanRound ? "clean" : round % 3 === 0 ? "other" : "blocker";
    const start = chain === 0 ? end - (5 - round) * 90_000 : atMs + (round - 1) * (dayMs / 2 + 90_000);
    const parentIndex = chain * 4;
    return {
      threadId: item.threadId, parentId: `example-thread-${parentIndex + 1}`,
      chainId: `example-chain-${chain + 1}`, round, verdict, start, end: start + 60_000,
      roundSource: round % 2 ? "marker" : "package_heuristic",
      reviewer: models[chain % models.length]!, implementer: models[Math.floor(parentIndex / 2) % models.length]!,
      newBlockers: verdict === "other" ? null : Number(round > 1 && verdict === "blocker"),
    };
  });
}

export function fixtureInsights(filters: InsightFilters, start: number | null, end: number) {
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
    v3AsOfMs: end,
    v3Reviews: fixtureReviews(examples, end),
    v3Contexts: examples.map(({ context }) => context),
    v3Places: examples.map(fixturePlace),
    v3Writes: examples.flatMap(fixtureWrites),
    reviews: examples.map(({ item, record, atMs, index }) => ({
      threadId: item.threadId, parentId: null, reviewerModel: item.model!, model: item.model, title: null, round: [1, 1, 1, 1, 2, 2, 3, 4][index % 8]!,
      verdict: index % 9 === 0 ? "other" : index % 4 < 2 ? "clean" : "blocker",
      score: index % 9 === 0 ? null : 6 + (index % 9) / 2, start: atMs, end: atMs + 60_000, netLoc: record.netLoc,
    })),
    v2ContextPareto: {
      thresholdTokens: contextThresholdTokens,
      groups: [...groups.values()].map((entries) => {
        const peaks = entries.map(({ record }) => record.peakContextTokens!);
        return { harness: entries[0]!.record.harness, role: entries[0]!.record.role, peak: boxplotBootstrapCI(peaks),
          final: boxplotBootstrapCI(entries.map(({ context }) => context.points.at(-1)!.contextTotalTokens)),
          overThreshold: wilsonCI(peaks.filter((peak) => peak > contextThresholdTokens).length, peaks.length), evidenceLevel: "E1" as const };
      }),
      sawtooth: examples.slice(0, 12).map(({ context }) => context),
      pareto: examples.map(({ item, record, index }) => {
        const totalTokens = 55_000 + (index % 16) ** 2 * 8300;
        return { ...item, carryCostTokens: record.carryCostTokens, totalTokens, reworkRatio: record.reworkRatio,
          netLocPer100k: record.netLoc! * 100_000 / totalTokens,
          frictionScore: record.errorRetries + record.duplicateFetches + Number(record.reworkLoc! > 0), frontier: false };
      }),
    },
    gitLanes, worktreeLanes,
    records: examples.map(({ record }) => record),
    skills: Object.fromEntries(examples.map(({ record, index }) => [record.threadId, [skills[index % skills.length]!]])),
  };
}

function fixtureFlythrough(threadId: string, atMs: number, file: string): FlythroughData {
  const diff = `--- a/${file}\n+++ b/${file}\n@@ -1 +1 @@\n-return rows.filter(Boolean);\n+return rows.filter((row) => row !== null);`;
  const steps = [
    { role: "user", kind: "user", title: null, excerpt: "Keep zero-valued rows when normalizing parser output.", diffText: null },
    { role: "assistant", kind: "assistant_message", title: null, excerpt: "The current filter drops both null and zero.", diffText: null },
    { role: "tool", kind: "tool", title: "edit_file", excerpt: "Updated the filter in the example parser.", diffText: diff },
    { role: "tool", kind: "tool", title: "verify", excerpt: "3 parser checks passed.", diffText: null },
  ];
  return {
    localSidecar: false,
    items: steps.map((step, i) => ({
      ...step, id: i + 1, threadId, spanId: `${threadId}-step-${i}`, tsMs: atMs + i * 10_000, hasDiff: Boolean(step.diffText),
    })),
  };
}

export function fixtureForensics(threadId: string, end: number): Omit<ForensicsData, "source"> | null {
  const index = Number(/^example-thread-(\d+)$/.exec(threadId)?.[1]) - 1;
  if (!Number.isInteger(index) || index < 0 || index >= 42) return null;
  const { item, context, atMs } = example(index, end);
  const file = "src/example-parser.ts";
  const ref = (i: number) => ({ spanId: `${threadId}-step-${i}`, threadId });
  return { ...item, context, flythrough: fixtureFlythrough(threadId, atMs, file), linkedThreads: [{ ...example((index + 1) % 42, end).item, relation: "child" }],
    topCarryCostSpans: [{ ...ref(1), atMs: atMs + 10_000, tool: "read_file", resultTokensEst: 1800,
      remainingLlmTurns: 3, carryCostTokens: 7200 }],
    episodes: [{ mode: "duplicate_fetch", primaryFile: file, primaryTool: "read_file", causeDomain: "unattributed",
      evidenceLevel: "E2", evidenceRefs: [ref(1), ref(4)],
      backwardSlice: ["user", "tool", "llm", "tool", "tool"].map((kind, i) => ({ ...ref(i), kind,
        atMs: atMs + i * 10_000, tool: kind === "tool" ? "read_file" : null, files: kind === "tool" ? [file] : [],
        moreCount: 0, inDependencySlice: true })) }],
  };
}
