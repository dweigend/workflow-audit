import { graphIRToMermaid } from "@workflow-audit/contracts";
import type { AuditFinding, GraphIR, NormalizedSpan, OrchestrationTree, PolicyProfile, ThreadSummary } from "@workflow-audit/contracts";
import orchestration from "../../../../../packages/contracts/fixtures/orchestration.json";
import singleThread from "../../../../../packages/contracts/fixtures/single-thread.json";
import type { Dataset, GraphKind } from "#lib/types.ts";
import { sumTokens, threadNodeIds } from "./thread-rows";

// The contracts package validates these fixtures against the v1 schemas in both languages.
const graphs = singleThread.GraphIR as GraphIR[];
const singles = singleThread.ThreadSummary as ThreadSummary[];
const trees = orchestration.OrchestrationTree as OrchestrationTree[];
const threads = [...singles, ...trees.flatMap((tree) => tree.threads)];
const spans = [...singleThread.NormalizedSpan, ...orchestration.NormalizedSpan] as NormalizedSpan[];
const findings = singleThread.AuditFinding as AuditFinding[];

function graphFor(thread: ThreadSummary): { kind: GraphKind; graph: GraphIR; tree: OrchestrationTree | null } | null {
  const tree = trees.find((t) => t.threads.some((s) => s.threadId === thread.threadId));
  if (tree) return { kind: "orchestration_tree", graph: tree.graph, tree };
  // Single-thread fixtures pair GraphIR and ThreadSummary by position.
  const graph = graphs[singles.indexOf(thread)];
  return graph ? { kind: "single_thread", graph, tree: null } : null;
}

/** Public demo data from `packages/contracts/fixtures`, used when no local store exists. */
export function fixtureDataset(reason: string): Dataset {
  return {
    source: { kind: "fixtures", reason },
    threads: () => threads.map((thread) => ({
      threadId: thread.threadId,
      title: thread.title ?? thread.threadId,
      harness: thread.harness,
      startedAtMs: thread.startedAtMs,
      findingCount: findings.filter((finding) => finding.threadId === thread.threadId).length,
      hasGraph: graphFor(thread) !== null,
    })),
    threadTokens(id) {
      const harness = threads.find((thread) => thread.threadId === id)?.harness ?? "";
      return sumTokens(spans.filter((span) => span.threadId === id && span.kind === "llm")
        .map((span) => ({ usage: span.tokenUsage, harness, sourceId: span.sourceId })));
    },
    thread(threadId) {
      const thread = threads.find((t) => t.threadId === threadId);
      if (!thread) return null;
      const owner = graphFor(thread);
      if (!owner) return null;
      const members = owner.tree ? owner.tree.threads.map((t) => t.threadId) : [threadId];
      const isRoot = owner.tree?.rootThreadId === threadId;
      return {
        thread,
        graphKind: owner.kind,
        graph: owner.graph,
        tree: owner.tree,
        spans: spans.filter((span) => members.includes(span.threadId)),
        eventEvidence: [],
        findings: findings.filter((f) => members.includes(f.threadId)),
        profiles: orchestration.PolicyProfile as PolicyProfile[],
        focusNodeIds: owner.tree && !isRoot ? threadNodeIds(owner.graph, threadId) : [],
        mermaid: graphIRToMermaid(owner.graph),
      };
    },
  };
}
