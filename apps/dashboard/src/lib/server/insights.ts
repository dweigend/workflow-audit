import {
  insightWindows, numericInsightMetrics, type ContextSeries, type ForensicsData, type FunnelDataset,
  type InsightFilters, type InsightsData, type ReviewRound, type SliceStep, type ThreadLabel, type ThreadParameters,
  type WorktreeClass, type WorktreeLane,
} from "#lib/insights-types.ts";
import { baseModel } from "#lib/insights/format.ts";
import { boxplotBootstrapCI, funnelCurves, spearmanRho, wilsonCI } from "#lib/stats.ts";
import { createHash } from "node:crypto";
import { fixtureForensics, fixtureInsights } from "./insights-fixture";
import {
  contextThresholdTokens, readInsightsStore, windowStart,
  type ContextSpan, type FileOp, type InsightsSource, type Review, type Session, type Span,
} from "./insights-source";

type Data = Omit<InsightsData, "source" | "filters" | "windowStartMs" | "windowEndMs">;
type Carry = ForensicsData["topCarryCostSpans"][number];
interface Repeat { mode: string; spanId: string; prior: string }
interface Edit { at: number; net: number }
interface Trace {
  edits: Edit[];
  firstWrite: number;
  lastWrite: number;
  writes: number;
  records: ThreadParameters;
  finalContext: number | null;
  contextThread: string;
  totalTokens: number;
}

const writeOps = new Set(["create", "write", "edit", "delete"]);
const fetchTools = new Set(["read", "read_file", "read_text_file", "get_file_contents", "file_search",
  "web_search", "web_fetch", "webfetch", "fetch", "search", "grep", "glob"]);
const genericErrors = new Set(["tool_error", "error", "failed"].map((value) =>
  createHash("sha256").update(JSON.stringify(value)).digest("hex")));
const roundLabels = ["R1", "R2", "R3", "R4+"] as const;
const startTimedKinds = new Set(["llm", "compaction", "run", "turn", "user"]);

export function parseInsightFilters(params: URLSearchParams): InsightFilters | null {
  const window = params.get("window") ?? "30d";
  if (!insightWindows.some((value) => value === window)) return null;
  return { window: window as InsightFilters["window"], project: params.get("project") || null,
    harness: params.get("harness") || null, model: baseModel(params.get("model")) || null };
}

function group<T>(items: Iterable<T>, key: (item: T) => string): Map<string, T[]> {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const id = key(item);
    const entries = groups.get(id);
    if (entries) entries.push(item);
    else groups.set(id, [item]);
  }
  return groups;
}

function label({ threadId, title, harness, model, projectName }: ThreadLabel): ThreadLabel {
  return { threadId, title, harness, model, projectName };
}

function inCohort(session: Session, filters: InsightFilters, model = session.model): boolean {
  return (!filters.project || filters.project === session.projectName || filters.project === session.projectKey) &&
    (!filters.harness || filters.harness === session.harness) && (!filters.model || filters.model === model);
}

function contextValue(span: ContextSpan, session: Session, isT3: boolean): number {
  return span.context || (!isT3 && session.harness === "claude_code"
    ? (span.input ?? 0) + (span.cacheRead ?? 0) + (span.cacheWrite ?? 0) : 0);
}

function contextSeries(session: Session, spans: ContextSpan[], sourceThreadId: string): ContextSeries {
  const isT3 = session.members.some((member) => member.threadId === sourceThreadId && member.isT3);
  const series: ContextSeries = { ...label(session), sourceThreadId, callUnit: isT3 ? "t3_turn" : "native_call",
    points: [], compactionTimestampsMs: [], thresholdCrossingsMs: [] };
  let call = 0;
  let above = false;
  for (const span of spans) {
    if (span.kind === "compaction") series.compactionTimestampsMs.push(span.at);
    if (span.kind !== "llm") continue;
    call++;
    const contextTotalTokens = contextValue(span, session, isT3);
    if (contextTotalTokens <= 0) continue;
    if (!above && contextTotalTokens > contextThresholdTokens) series.thresholdCrossingsMs.push(span.at);
    above = contextTotalTokens > contextThresholdTokens;
    series.points.push({ call, atMs: span.at, spanId: span.spanId, contextTotalTokens });
  }
  return series;
}

function resultAt(span: Span): number {
  return span.at + (startTimedKinds.has(span.kind) ? 0 : span.duration);
}

function compareCompletion(a: Span, b: Span): number {
  return resultAt(a) - resultAt(b) || (a.spanId < b.spanId ? -1 : Number(a.spanId > b.spanId));
}

function carrySpans(spans: Span[], threadId: string): Carry[] {
  const measured = new Set(spans.filter((span) => span.resultTokens && span.resultTokens > 0).map((span) => span.spanId));
  const events = spans.filter((span) => span.kind === "llm" || span.kind === "compaction" ||
    (measured.has(span.spanId) && ["tool", "tool_substep", "system"].includes(span.kind) &&
      !(span.kind === "tool_substep" && span.parentSpanId && measured.has(span.parentSpanId))));
  events.sort((a, b) => compareCompletion(b, a));
  let later = 0;
  const results: Carry[] = [];
  for (const span of events) {
    if (span.kind === "compaction") later = 0;
    else if (span.kind === "llm") later++;
    else results.push({ threadId, spanId: span.spanId, tool: span.tool, atMs: resultAt(span),
      resultTokensEst: span.resultTokens!, remainingLlmTurns: later, carryCostTokens: span.resultTokens! * (later + 1) });
  }
  return results;
}

function repeats(spans: Span[], files: Map<string, FileOp[]>, writeTimes: number[]): Repeat[] {
  const priorErrors = new Map<string, string>();
  const priorFetches = new Map<string, string>();
  const results: Repeat[] = [];
  const tools = spans.filter((span) => (span.kind === "tool" || span.kind === "tool_substep") && span.tool && span.argsHash)
    .sort(compareCompletion);
  let epoch = 0;
  for (const span of tools) {
    while (epoch < writeTimes.length && writeTimes[epoch]! <= resultAt(span)) epoch++;
    const call = JSON.stringify([span.tool, span.argsHash]);
    if (span.errorHash && !genericErrors.has(span.errorHash)) {
      const key = `${call}/${span.errorHash}`;
      const prior = priorErrors.get(key);
      if (prior) results.push({ mode: "identical_error_retry", spanId: span.spanId, prior });
      priorErrors.set(key, span.spanId);
    }
    const ops = files.get(span.spanId) ?? [];
    if (!span.resultHash || span.errorHash || span.exitCode || ops.some((file) => writeOps.has(file.op))) continue;
    if (!fetchTools.has(span.tool!.toLowerCase()) && !ops.some((file) => file.op === "read")) continue;
    const key = `${epoch}/${call}/${span.resultHash}`;
    const prior = priorFetches.get(key);
    if (prior) results.push({ mode: "duplicate_fetch", spanId: span.spanId, prior });
    priorFetches.set(key, span.spanId);
  }
  return results;
}

function writeActivity(source: InsightsSource, session: Session, spans: Span[], files: Map<string, FileOp[]>) {
  const anchors = new Map(spans.map(({ spanId, at, duration }) => [spanId, { spanId, at, duration }]));
  const writes = Array.from(files.entries()).filter(([, ops]) => ops.some(({ op }) => writeOps.has(op)));
  if (writes.some(([id]) => !anchors.has(id))) {
    for (const anchor of source.editAnchors(session.threadId)) anchors.set(anchor.spanId, anchor);
  }
  const timed = writes.flatMap(([id, ops]) => {
    const anchor = anchors.get(id);
    return anchor ? [{ ...anchor, ops: ops.filter(({ op }) => writeOps.has(op)) }] : [];
  }).sort((a, b) => a.at - b.at || (a.spanId < b.spanId ? -1 : 1));
  let grossLoc = 0, netLoc = 0, reworkLoc = 0, firstWrite = Infinity, lastWrite = -Infinity;
  const touched = new Set<string>();
  const edits: Edit[] = [];
  for (const { at, duration, ops } of timed) {
    firstWrite = Math.min(firstWrite, at);
    lastWrite = Math.max(lastWrite, at + duration);
    const paths = new Set<string>();
    for (const { path, added, deleted } of ops) {
      paths.add(path);
      if (added === null && deleted === null) continue;
      const net = (added ?? 0) - (deleted ?? 0);
      const gross = (added ?? 0) + (deleted ?? 0);
      if (touched.has(path)) reworkLoc += gross;
      grossLoc += gross;
      netLoc += net;
      edits.push({ at, net });
    }
    for (const path of paths) touched.add(path);
  }
  return { edits, firstWrite, lastWrite, writes: timed.length, grossLoc, netLoc, reworkLoc, touched,
    writeTimes: timed.map(({ at, duration }) => at + duration).sort((a, b) => a - b) };
}

function measure(source: InsightsSource, session: Session, reviewRounds: number): Trace {
  const spans = source.spans(session.threadId);
  const files = group(source.fileOps(session.threadId), (file) => file.spanId);
  const activity = writeActivity(source, session, spans, files);
  const retry = repeats(spans, files, activity.writeTimes);
  const context = contextSummary(source, session, spans);
  const { grossLoc, netLoc, reworkLoc, touched, edits, firstWrite, lastWrite, writes } = activity;
  const records: ThreadParameters = {
    threadId: session.threadId, carryCostTokens: carrySpans(spans, session.threadId).reduce((sum, span) => sum + span.carryCostTokens, 0),
    peakContextTokens: context.peak, grossLoc: edits.length ? grossLoc : null, netLoc: edits.length ? netLoc : null,
    reworkLoc: edits.length ? reworkLoc : null, reworkRatio: grossLoc ? reworkLoc / grossLoc : null,
    touchedFiles: touched.size, toolCalls: spans.filter((span) => span.kind === "tool").length,
    errorRetries: retry.filter(({ mode }) => mode === "identical_error_retry").length,
    duplicateFetches: retry.filter(({ mode }) => mode === "duplicate_fetch").length,
    compactions: spans.filter((span) => span.kind === "compaction").length,
    reviewRounds, durationMs: Math.max(0, Math.min(source.end, session.endedAt ?? session.updatedAt) -
      Math.max(source.start ?? 0, session.startedAt)),
    harness: session.harness, model: session.model, projectName: session.projectName, worktreeClass: null, role: session.role,
  };
  const isT3 = session.t3?.threadId === session.threadId;
  const totalTokens = spans.reduce((sum, span) => {
    if (span.kind !== "llm") return sum;
    const input = span.input ?? 0;
    const cached = (span.cacheRead ?? 0) + (span.cacheWrite ?? 0);
    const inclusive =
      span.inclusive === 1 ||
      (span.inclusive === null &&
        (session.harness === "codex" ||
          session.harness === "antigravity" ||
          (isT3 && session.harness === "claude_code")));
    return sum + (inclusive ? Math.max(input, cached) : input + cached) + (span.output ?? 0);
  }, 0);
  return { edits, firstWrite, lastWrite, writes, records, contextThread: context.id, totalTokens, finalContext: context.final };
}

function contextSummary(source: InsightsSource, session: Session, spans: Span[]) {
  const isT3 = session.t3?.threadId === session.threadId;
  let id = session.threadId;
  let peak: number | null = null;
  let final: number | null = null;
  for (const span of spans) {
    if (span.kind !== "llm") continue;
    const context = contextValue(span, session, isT3);
    if (context > 0) {
      peak = Math.max(peak ?? 0, context);
      final = context;
    }
  }
  if (peak === null && session.t3 && !isT3) {
    id = session.t3.threadId;
    for (const { context } of source.t3Context(id)) {
      if (context !== null && context > 0) {
        peak = Math.max(peak ?? 0, context);
        final = context;
      }
    }
  }
  return { id, peak, final };
}

const roundMarker = /\bR([1-9]\d*)\b/i;
const packageNoise = new Set(("review reviews re rereview council check recheck prüft prüfen prüfung audit gate abnahme " +
  "verify verification independent blind final second zweites zweiter nochmal erneut again of the and und der die das " +
  "des den für for on von mit with nur lesen read only minimal low medium high xhigh max").split(" "));
const parallelReviewMs = 10 * 60_000;
const packageGapMs = 12 * 3_600_000;

function packageTokens(title: string | null): Set<string> {
  return new Set((title ?? "").toLowerCase().replace(/\([^)]*\)/g, " ").replace(/\bR[1-9]\d*\b/gi, " ")
    .split(/[^\p{L}\p{N}]+/u).filter((word) => word && !packageNoise.has(word)));
}

function overlap(a: Set<string>, b: Set<string>): number {
  let shared = 0;
  for (const word of a) if (b.has(word)) shared++;
  return a.size && b.size ? shared / (a.size + b.size - shared) : 0;
}

/**
 * The ingest counts every review under a parent as the next round, so an orchestrator that reviews ten
 * different packages reports R10. A round only advances when the same package is reviewed again: an
 * explicit `Rn` title marker wins; otherwise reviews of one parent are matched by title overlap, parallel
 * reviews within ten minutes share a round, and a `clean` verdict or a 12h pause closes the package.
 */
export function sequenceReviewRounds(reviews: Review[], parentOf: (review: Review) => string): Review[] {
  const rounds = new Map<Review, number>();
  for (const items of group(reviews, parentOf).values()) {
    const packages: { words: Set<string>; round: number; roundStart: number; lastEnd: number; closed: boolean }[] = [];
    for (const review of items.toSorted((a, b) => (a.start ?? a.end ?? 0) - (b.start ?? b.end ?? 0))) {
      const at = review.start ?? review.end ?? 0;
      const words = packageTokens(review.title);
      let match = packages.filter((item) => at - item.lastEnd <= packageGapMs)
        .map((item) => ({ item, score: overlap(words, item.words) })).sort((a, b) => b.score - a.score)[0];
      if (match && (match.score < 0.5 || (match.item.closed && at - match.item.roundStart > parallelReviewMs))) match = undefined;
      const current = match?.item ?? { words, round: 0, roundStart: -Infinity, lastEnd: at, closed: false };
      if (!match) packages.push(current);
      if (at - current.roundStart > parallelReviewMs) {
        current.round++;
        current.roundStart = at;
      }
      for (const word of words) current.words.add(word);
      current.lastEnd = Math.max(current.lastEnd, review.end ?? at);
      current.closed ||= review.verdict === "clean";
      const explicit = roundMarker.exec(review.title ?? "");
      if (explicit) {
        const markerRound = Number(explicit[1]);
        current.round = Math.max(current.round, markerRound);
        rounds.set(review, markerRound);
      } else {
        rounds.set(review, current.round);
      }
    }
  }
  return reviews.map((review) => ({ ...review, round: rounds.get(review) ?? review.round }));
}

interface Observation extends Review { reviewerModel: string; netLoc: number | null }

function reviewImpact(observations: Observation[]): Data["v1ReviewImpact"] {
  const reviewers = [...group(observations, (item) => item.reviewerModel)].map(([reviewerModel, items]) => {
    const values = items.flatMap(({ netLoc }) => netLoc === null ? [] : [netLoc]);
    const n = values.length;
    return {
      reviewerModel, netLoc: boxplotBootstrapCI(values), evidenceLevel: "E1" as const,
      pctGrew: wilsonCI(values.filter((value) => value > 0).length, n),
      pctShrank: wilsonCI(values.filter((value) => value < 0).length, n),
      pctUnchanged: wilsonCI(values.filter((value) => value === 0).length, n),
      sampleThreadIds: [...items].sort((a, b) => Number(a.netLoc === null) - Number(b.netLoc === null) ||
        (b.end ?? 0) - (a.end ?? 0)).slice(0, 5).map(({ threadId }) => threadId),
    };
  }).sort((a, b) => b.netLoc.n - a.netLoc.n || a.reviewerModel.localeCompare(b.reviewerModel));
  const round = ({ round }: Observation): ReviewRound => roundLabels[Math.min(Math.max((round ?? 1) - 1, 0), 3)]!;
  const rounds = [...group(observations, (item) => JSON.stringify([item.reviewerModel, round(item)])).values()].map((items) => {
    const clean = items.filter(({ verdict }) => verdict === "clean").length;
    const decided = clean + items.filter(({ verdict }) => verdict === "blocker").length;
    return { reviewerModel: items[0]!.reviewerModel, round: round(items[0]!), evidenceLevel: "E1" as const,
      score: boxplotBootstrapCI(items.flatMap(({ score }) => score === null || score < 0 || score > 10 ? [] : [score])),
      cleanRate: wilsonCI(clean, decided), otherReviews: items.length - decided };
  }).sort((a, b) => a.reviewerModel.localeCompare(b.reviewerModel) || a.round.localeCompare(b.round));
  return { reviewers, rounds };
}

function observations(
  source: InsightsSource, reviews: Review[], aliases: Map<string, Session>, traces: Map<string, Trace>, filters: InsightFilters,
): Observation[] {
  const parentOf = (review: Review) => aliases.get(review.parentId ?? "")?.threadId ?? review.parentId ?? review.threadId;
  const reviewGroups = group(reviews, parentOf);
  const implementers = group([...traces.keys()].map((id) => aliases.get(id)!).filter((s) => s.role === "implementation"),
    (s) => aliases.get(s.parentId ?? "")?.threadId ?? s.parentId ?? "");
  return reviews.flatMap((review) => {
    const reviewer = aliases.get(review.threadId);
    const at = review.end ?? review.start;
    const parent = aliases.get(parentOf(review));
    const reviewerModel = reviewer?.model ?? review.model ?? "Unknown model";
    if (at === null || at < (source.start ?? 0) || at > source.end) return [];
    if (filters.model && filters.model !== reviewerModel) return [];
    const metadata = reviewer ?? ((filters.project || filters.harness) ? source.label(review.threadId) : null);
    if (filters.harness && filters.harness !== metadata?.harness) return [];
    const projectKey = reviewer?.projectKey ?? parent?.projectKey;
    const projectName = metadata?.projectName ?? parent?.projectName;
    if (filters.project && filters.project !== projectKey && filters.project !== projectName) return [];
    const next = reviewGroups.get(parentOf(review))?.find((other) => other.start !== null && other.start > at)?.start ?? source.end + 1;
    const writers = [parent, ...(implementers.get(parentOf(review)) ?? [])];
    let netLoc: number | null = null;
    if (review.end !== null) {
      for (const writer of writers) {
        if (!writer || writer.role === "review") continue;
        for (const edit of traces.get(writer.threadId)?.edits ?? []) {
          if (edit.at > at && edit.at < next) netLoc = (netLoc ?? 0) + edit.net;
        }
      }
    }
    return [{ ...review, reviewerModel, netLoc }];
  });
}

function worktreeClass(session: Session, trace: Trace, writers: Session[], traces: Map<string, Trace>): WorktreeClass {
  if (!trace.writes) return "read_only_worktree";
  const concurrent = writers.some((peer) => {
    if (peer === session || !(session.rootHash && peer.rootHash === session.rootHash ||
      session.projectKey && peer.projectKey === session.projectKey)) return false;
    const other = traces.get(peer.threadId)!;
    return other.firstWrite <= trace.lastWrite && other.lastWrite >= trace.firstWrite;
  });
  return concurrent ? "justified_concurrent_write" : "single_writer_overhead";
}

function worktreeLanes(sessions: Session[], selected: Set<Session>, traces: Map<string, Trace>): WorktreeLane[] {
  const writers = sessions.filter((session) => traces.get(session.threadId)!.writes);
  const inWorktree = sessions.filter(({ t3 }) => t3 && (t3.worktree || t3.strategy === "worktree" ||
    t3.strategy === "existing_worktree" || t3.trigger === "git_worktree_add"));
  const keyOf = (session: Session) => session.branch ? JSON.stringify([session.rootHash ?? session.projectKey, session.branch]) : null;
  const worktreeWrites = new Map<string, number>();
  for (const session of inWorktree) {
    const key = keyOf(session);
    if (key) worktreeWrites.set(key, (worktreeWrites.get(key) ?? 0) + traces.get(session.threadId)!.writes);
  }
  return inWorktree.flatMap((session) => {
    const t3 = session.t3!;
    const trace = traces.get(session.threadId)!;
    const worktreeKey = keyOf(session);
    const classification = worktreeClass(session, trace, writers, traces);
    trace.records.worktreeClass = classification;
    return selected.has(session) ? [{ ...label(session), branch: session.branch, worktreeStrategy: t3.strategy,
      worktreeTrigger: t3.trigger, startedAtMs: t3.startedAt, endedAtMs: t3.endedAt, lastActivityMs: session.updatedAt, writes: trace.writes,
      worktreeKey, worktreeWrites: worktreeKey ? worktreeWrites.get(worktreeKey)! : null, classification }] : [];
  });
}

function laneView(gitLanes: Data["v3WorktreeLanes"]["gitLanes"], worktreeLanes: WorktreeLane[]): Data["v3WorktreeLanes"] {
  const n = worktreeLanes.length;
  const worktrees = new Map(worktreeLanes.flatMap((lane) => lane.worktreeKey ? [[lane.worktreeKey, lane.worktreeWrites!] as const] : []));
  return {
    gitLanes, worktreeLanes,
    readOnlyRate: wilsonCI(worktreeLanes.filter((lane) => lane.classification === "read_only_worktree").length, n),
    concurrentWriteRate: wilsonCI(worktreeLanes.filter((lane) => lane.classification === "justified_concurrent_write").length, n),
    readOnlyWorktreeRate: wilsonCI([...worktrees.values()].filter((writes) => writes === 0).length, worktrees.size),
  };
}

function friction(record: ThreadParameters): number {
  return record.errorRetries + record.duplicateFetches + Number((record.reworkLoc ?? 0) > 0);
}

type ParetoPoint = Data["v2ContextPareto"]["pareto"][number];

// Minimize measured carry cost and observed friction. Equal coordinates share frontier status.
function paretoFrontier(points: ParetoPoint[]): ParetoPoint[] {
  let best = Infinity;
  let bestCost = -1;
  return points.sort((a, b) => a.carryCostTokens - b.carryCostTokens || a.frictionScore - b.frictionScore).map((point) => {
    if (point.carryCostTokens <= 0) return point;
    const frontier = point.frictionScore < best || (point.frictionScore === best && point.carryCostTokens === bestCost);
    if (point.frictionScore < best) {
      best = point.frictionScore;
      bestCost = point.carryCostTokens;
    }
    return { ...point, frontier };
  });
}

function contextPareto(source: InsightsSource, sessions: Session[], traces: Map<string, Trace>): Data["v2ContextPareto"] {
  const measured = sessions.filter((session) => traces.get(session.threadId)!.finalContext !== null);
  const groups = [...group(measured, ({ harness, role }) => JSON.stringify([harness, role])).values()].map((items) => {
    const peak = items.map((item) => traces.get(item.threadId)!.records.peakContextTokens!);
    const final = items.map((item) => traces.get(item.threadId)!.finalContext!);
    return { harness: items[0]!.harness, role: items[0]!.role, peak: boxplotBootstrapCI(peak),
      final: boxplotBootstrapCI(final), overThreshold: wilsonCI(peak.filter((value) => value > contextThresholdTokens).length, peak.length),
      evidenceLevel: "E1" as const };
  });
  const peak = (session: Session) => traces.get(session.threadId)!.records.peakContextTokens!;
  const featured = new Set([
    ...measured.filter((session) => session.orchestrator).slice(0, 8),
    ...[...measured].sort((a, b) => peak(b) - peak(a)).slice(0, 12),
  ]);
  const sawtooth = [...featured].map((session) => {
    const id = traces.get(session.threadId)!.contextThread;
    return contextSeries(session, id === session.threadId ? source.spans(id) : source.t3Context(id, true), id);
  });
  const pareto = paretoFrontier(sessions.map((session) => {
    const { records, totalTokens } = traces.get(session.threadId)!;
    return { ...label(session), carryCostTokens: records.carryCostTokens, totalTokens, reworkRatio: records.reworkRatio,
      netLocPer100k: totalTokens > 0 && records.netLoc !== null ? records.netLoc * 100_000 / totalTokens : null,
      frictionScore: friction(records), frontier: false };
  }));
  return { thresholdTokens: contextThresholdTokens, groups, sawtooth, pareto };
}

type FunnelInput = { record: ThreadParameters; skills: string[] };
const funnelBasis = "Observed counts threads with a repeated error, duplicate fetch, or measured rework. Expected sums " +
  "same-cohort rates stratified by role and changed-file count (0, 1–3, 4–10, 11+). Strata below 10 threads use the " +
  "cohort rate. Control limits are Poisson-style 1 ± z/√E around O/E = 1, plotted against E.";

function explorer(records: ThreadParameters[], input: FunnelInput[], cohortThreads = records.length): Data["v4Explorer"] {
  const columns = numericInsightMetrics.map((key) => records.map((record) => record[key]));
  const spearman = columns.map((x, i) => columns.map((y, j) => j < i ? null : spearmanRho(x, y)));
  const eligible = input.filter(({ record }) => record.toolCalls > 0 || record.grossLoc !== null || friction(record) > 0);
  const positive = (item: FunnelInput) => Number(friction(item.record) > 0);
  const rate = (items: FunnelInput[]) => items.reduce((sum, item) => sum + positive(item), 0) / items.length;
  const baseline = eligible.length ? rate(eligible) : null;
  const strata = (item: FunnelInput) => {
    const { role, touchedFiles } = item.record;
    return `${role}/${touchedFiles === 0 ? 0 : touchedFiles <= 3 ? 1 : touchedFiles <= 10 ? 2 : 3}`;
  };
  const rates = new Map([...group(eligible, strata)].map(([key, items]) => [key, items.length >= 10 ? rate(items) : baseline!]));
  const funnels: FunnelDataset[] = (["model", "project", "skill"] as const).map((by) => {
    const labeled = eligible.flatMap((item) => {
      const names = by === "skill" ? item.skills : [by === "model" ? item.record.model : item.record.projectName];
      return names.flatMap((name) => name ? [{ item, name }] : []);
    });
    const points = [...group(labeled, ({ name }) => name)].map(([label, members]) => {
      const n = members.length;
      const observed = members.reduce((sum, { item }) => sum + positive(item), 0);
      const expected = members.reduce((sum, { item }) => sum + rates.get(strata(item))!, 0);
      return { label, n, observed, expected, observedRate: observed / n,
        expectedRate: expected / n, observedExpectedRatio: expected ? observed / expected : null };
    }).sort((a, b) => b.n - a.n || a.label.localeCompare(b.label));
    return { by, expectedRate: baseline, points, curves: baseline === null ? [] : funnelCurves(baseline, points[0]?.n ?? 0) };
  });
  return { records, metrics: numericInsightMetrics, funnelBasis, funnels, cohortThreads,
    spearman: spearman.map((row, i) => row.map((cell, j) => cell ?? spearman[j]![i]!)) };
}

function sqliteInsights(source: InsightsSource, filters: InsightFilters): Data {
  const stored = source.reviews();
  const { sessions, aliases } = source.sessions(stored);
  const reviews = sequenceReviewRounds(stored, (review) => aliases.get(review.parentId ?? "")?.threadId ?? review.parentId ?? review.threadId);
  sessions.sort((a, b) => b.updatedAt - a.updatedAt || a.threadId.localeCompare(b.threadId));
  const selected = sessions.filter((session) => inCohort(session, filters));
  const reviewedParents = group(reviews.filter(({ end, start }) => (end ?? start ?? 0) >= (source.start ?? 0) &&
    (end ?? start ?? 0) <= source.end), (review) => aliases.get(review.parentId ?? "")?.threadId ?? review.parentId ?? "");
  const traces = new Map(sessions.map((session) => {
    const rounds = new Set(reviewedParents.get(session.threadId)?.map((review) => review.round ?? review.threadId));
    return [session.threadId, measure(source, session, rounds.size)];
  }));
  const worktrees = worktreeLanes(sessions, new Set(selected), traces);
  const gitLanes = source.gitLanes().flatMap((lane) => {
    const linked = aliases.get(lane.threadId ?? "");
    const projectName = linked?.projectName ?? (lane.threadId ? source.label(lane.threadId)?.projectName : null) ?? null;
    const repoMatches = !filters.project || filters.project === lane.repoKey || filters.project === projectName;
    const selectedSession = linked && inCohort(linked, filters);
    const inScope = lane.status === "still_open" || source.start === null ||
      [lane.createdAtMs, lane.mergedAtMs, lane.branchDeletedAtMs, lane.worktreeRemovedAtMs, linked?.updatedAt]
        .some((at) => at != null && at >= source.start! && at <= source.end);
    if (!inScope || (!selectedSession && !(repoMatches && !filters.model && !filters.harness))) return [];
    return [{ ...lane, threadId: linked?.threadId ?? lane.threadId, projectName }];
  });
  const sampled = selected.slice(0, 2500);
  const records = sampled.map((session) => traces.get(session.threadId)!.records);
  return {
    v1ReviewImpact: reviewImpact(observations(source, reviews, aliases, traces, filters)),
    v2ContextPareto: contextPareto(source, selected, traces),
    v3WorktreeLanes: laneView(gitLanes, worktrees),
    v4Explorer: explorer(records, sampled.map((session, index) => ({ record: records[index]!,
      skills: source.skills(session.members.map((member) => member.threadId)) })), selected.length),
  };
}

const causes: Record<string, string> = {
  instruction_delivery_gap: "orchestration_tool", delegation_failed: "orchestration_tool",
  handoff_failed: "orchestration_tool", tool_unavailable: "orchestration_tool", model_routing_mismatch: "orchestration_tool",
  task_conflict: "task", requirement_change: "task", acceptance_criteria_conflict: "task",
  skill_load_failed: "prompt_skill", skill_conflict: "prompt_skill", instruction_conflict: "prompt_skill",
  confirmed_model_failure: "model", confirmed_model_pair_failure: "model_pair",
};

function sliceGraph(spans: Span[], files: Map<string, FileOp[]>, signals: Repeat[]) {
  const edges = new Map<string, Set<string>>();
  const previousFile = new Map<string, string>();
  let turn: string | null = null;
  let call: string | null = null;
  let pending: string[] = [];
  let previousCompaction: string | null = null;
  const link = (id: string, from: string | null) => {
    if (!from || id === from) return;
    const set = edges.get(id) ?? new Set<string>();
    set.add(from);
    edges.set(id, set);
  };
  for (const span of spans) {
    const { spanId, kind } = span;
    link(spanId, span.parentSpanId);
    if (kind === "user" || kind === "turn" || kind === "run") {
      turn = spanId;
      call = null;
    } else if (kind === "llm") {
      link(spanId, turn);
      link(spanId, call);
      link(spanId, previousCompaction);
      for (const prior of pending) link(spanId, prior);
      pending = [];
      call = spanId;
      previousCompaction = null;
    } else if (kind === "compaction") {
      link(spanId, call);
      for (const prior of pending) link(spanId, prior);
      pending = [];
      call = null;
      previousCompaction = spanId;
    } else {
      link(spanId, call ?? turn);
      if (span.resultTokens && span.tool) pending.push(spanId);
    }
    for (const file of files.get(spanId) ?? []) {
      link(spanId, previousFile.get(file.path) ?? null);
      if (writeOps.has(file.op)) previousFile.set(file.path, spanId);
    }
  }
  for (const signal of signals) link(signal.spanId, signal.prior);
  return edges;
}

function episodeSignals(spans: Span[], files: Map<string, FileOp[]>, carries: Carry[]): Repeat[] {
  const lastWrite = new Map<string, { first: string; count: number }>();
  const signals = repeats(spans, files, spans.filter((span) =>
    files.get(span.spanId)?.some(({ op }) => writeOps.has(op))).map(resultAt).sort((a, b) => a - b));
  for (const span of spans) {
    const paths = new Set((files.get(span.spanId) ?? []).filter(({ op }) => writeOps.has(op)).map(({ path }) => path));
    for (const path of paths) {
      const prior = lastWrite.get(path);
      if (!prior) lastWrite.set(path, { first: span.spanId, count: 1 });
      else if (++prior.count >= 3) signals.push({ mode: "reedit_drift", spanId: span.spanId, prior: prior.first });
    }
    if (causes[span.kind]) signals.push({ mode: span.kind, spanId: span.spanId, prior: span.spanId });
  }
  const calls = spans.filter(({ kind }) => kind === "llm");
  for (const carry of carries.filter((item) => item.resultTokensEst >= 1000 && item.remainingLlmTurns > 0).slice(0, 5)) {
    const consumer = calls.find(({ at, spanId }) => at > carry.atMs || (at === carry.atMs && spanId > carry.spanId));
    if (consumer) signals.push({ mode: "context_carry", spanId: consumer.spanId, prior: carry.spanId });
  }
  return signals;
}

function backwardSlice(anchor: string, prior: string, edges: Map<string, Set<string>>, spans: Span[], index: Map<string, number>) {
  const visited = new Set([anchor, prior]);
  const pending = [...visited].filter((id) => index.has(id));
  const dependencies: string[] = [];
  for (let i = 0; i < pending.length && dependencies.length < 15; i++) {
    const id = pending[i]!;
    dependencies.push(id);
    const parents = [...(edges.get(id) ?? [])].filter((from) => index.has(from)).sort((a, b) => index.get(b)! - index.get(a)!);
    for (const from of parents) {
      if (!visited.has(from) && index.get(from)! < index.get(id)!) {
        visited.add(from);
        pending.push(from);
      }
    }
  }
  const selected = new Set(dependencies);
  const anchorIndex = index.get(anchor)!;
  // Include adjacent prior events when the trace has fewer than five observed links.
  for (let i = anchorIndex - 1; selected.size < 5 && i >= 0; i--) selected.add(spans[i]!.spanId);
  return { dependencies: new Set(dependencies), selected: [...selected].sort((a, b) => index.get(a)! - index.get(b)!) };
}

function compactEpisodes(threadId: string, spans: Span[], files: Map<string, FileOp[]>, carries: Carry[]): ForensicsData["episodes"] {
  const signals = episodeSignals(spans, files, carries);
  const index = new Map(spans.map(({ spanId }, i) => [spanId, i]));
  signals.sort((a, b) => index.get(a.spanId)! - index.get(b.spanId)!);
  const edges = sliceGraph(spans, files, signals);
  const roots = new Map<string, string>();
  const grouped = group(signals, ({ mode, spanId, prior }) => {
    const root = roots.get(JSON.stringify([mode, prior])) ?? prior;
    roots.set(JSON.stringify([mode, spanId]), root);
    return JSON.stringify([mode, root]);
  });
  const toSpan = (id: string) => spans[index.get(id)!]!;
  const ref = (spanId: string) => ({ spanId, threadId });
  const ranked = [...grouped.values()].sort((a, b) => b.length - a.length ||
    index.get(b.at(-1)!.spanId)! - index.get(a.at(-1)!.spanId)!);
  return ranked.slice(0, 5).map((items) => {
    const { mode, spanId } = items.at(-1)!;
    const root = items[0]!.prior;
    const { selected, dependencies } = backwardSlice(spanId, root, edges, spans, index);
    const cause = selected.find((id) => dependencies.has(id) && causes[toSpan(id).kind]);
    const primary = [spanId, root, cause].filter((id) => id !== undefined);
    const primaryFile = primary.flatMap((id) => files.get(id) ?? []).sort((a, b) => Number(a.op === "read") - Number(b.op === "read"))[0]?.path ?? null;
    const backward = selected.map((id): SliceStep => {
      const span = toSpan(id);
      const paths = [...new Set((files.get(id) ?? []).map(({ path }) => path))].sort();
      return { ...ref(id), atMs: resultAt(span), kind: span.kind, tool: span.tool, files: paths.slice(0, 3),
        moreCount: Math.max(0, paths.length - 3), inDependencySlice: dependencies.has(id) };
    });
    return { mode, primaryFile, primaryTool: primary.map((id) => toSpan(id).tool).find(Boolean) ?? null,
      causeDomain: cause ? causes[toSpan(cause).kind]! : "unattributed", evidenceLevel: "E2",
      evidenceRefs: Array.from(new Set(primary)).map(ref), backwardSlice: backward };
  });
}

function sqliteForensics(source: InsightsSource, id: string): Omit<ForensicsData, "source"> | null {
  const { sessions } = source.sessions([], id);
  const session = sessions[0];
  if (!session) return null;
  const spans = source.spans(session.threadId, true).sort(compareCompletion);
  const files = group(source.fileOps(session.threadId), (file) => file.spanId);
  const carries = carrySpans(spans, session.threadId).sort((a, b) => b.carryCostTokens - a.carryCostTokens);
  const ids = session.members.map((member) => member.threadId);
  const relations = [...ids.map((threadId) => ({ threadId, relation: "session" as const })), ...source.relatedThreadIds(ids)];
  const seen = new Set([session.threadId]);
  const linkedThreads = relations.flatMap(({ threadId, relation }) => {
    if (seen.has(threadId)) return [];
    seen.add(threadId);
    const thread = source.label(threadId);
    return thread ? [{ ...thread, relation }] : [];
  });
  let context = contextSeries(session, spans, session.threadId);
  if (!context.points.length && session.t3 && session.t3.threadId !== session.threadId) {
    const t3Id = session.t3.threadId;
    context = contextSeries(session, source.t3Context(t3Id, true), t3Id);
  }
  return { ...label(session), linkedThreads, context,
    topCarryCostSpans: carries.filter((span) => span.tool !== null).slice(0, 5),
    episodes: compactEpisodes(session.threadId, spans, files, carries) };
}

/** GET /api/insights?window=30d&harness=codex */
export async function loadInsights(filters: InsightFilters, end = Date.now(), dataDir?: string): Promise<InsightsData> {
  const start = windowStart(filters, end);
  const result = await readInsightsStore(start, end, (source) => sqliteInsights(source, filters), dataDir);
  const metadata = { filters, windowStartMs: start, windowEndMs: end };
  if ("value" in result) return { ...result.value, ...metadata, source: { kind: "sqlite" } };
  return { ...fixtureInsights(filters, start, end, { reviewImpact, explorer, laneView, paretoFrontier }),
    ...metadata, source: { kind: "fixture", reason: result.reason } };
}

/** GET /api/forensics/example-thread-1 */
export async function loadForensics(threadId: string, end = Date.now(), dataDir?: string): Promise<ForensicsData | null> {
  const result = await readInsightsStore(null, end, (source) => sqliteForensics(source, threadId), dataDir);
  if ("value" in result) return result.value && { ...result.value, source: { kind: "sqlite" } };
  const fixture = fixtureForensics(threadId, end);
  return fixture && { ...fixture, source: { kind: "fixture", reason: result.reason } };
}
