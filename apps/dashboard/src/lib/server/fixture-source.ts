import {
  graphIRToMermaid,
  type AuditFinding,
  type GraphIR,
  type NormalizedSpan,
  type OrchestrationTree,
  type PolicyProfile,
  type ThreadSummary,
} from "@workflow-audit/contracts";
import orchestration from "../../../../../packages/contracts/fixtures/orchestration.json";
import singleThread from "../../../../../packages/contracts/fixtures/single-thread.json";
import type { DataSourceInfo, Dataset } from "#lib/types.ts";
import { demoSeries } from "./demo-series";
import { scoreThread, threadNodeIds, type ThreadGraph } from "./thread-rows";

interface FixtureBundle {
  graphs: GraphIR[];
  trees: OrchestrationTree[];
  threads: ThreadSummary[];
  spans: NormalizedSpan[];
  findings: AuditFinding[];
  profiles: PolicyProfile[];
}

function loadBundle(): FixtureBundle {
  // The contracts package validates these fixtures against the v1 schemas in both languages.
  const single = singleThread as unknown as {
    GraphIR: GraphIR[];
    ThreadSummary: ThreadSummary[];
    NormalizedSpan: NormalizedSpan[];
    AuditFinding: AuditFinding[];
  };
  const tree = orchestration as unknown as {
    OrchestrationTree: OrchestrationTree[];
    NormalizedSpan: NormalizedSpan[];
    PolicyProfile: PolicyProfile[];
  };
  return {
    graphs: single.GraphIR,
    trees: tree.OrchestrationTree,
    threads: [...single.ThreadSummary, ...tree.OrchestrationTree.flatMap((t) => t.threads)],
    spans: [...single.NormalizedSpan, ...tree.NormalizedSpan],
    findings: single.AuditFinding,
    profiles: tree.PolicyProfile,
  };
}

function graphFor(bundle: FixtureBundle, thread: ThreadSummary): ThreadGraph | null {
  const tree = bundle.trees.find((t) => t.threads.some((s) => s.threadId === thread.threadId));
  if (tree) return { kind: "orchestration_tree", graph: tree.graph, tree };
  // Single-thread fixtures pair GraphIR and ThreadSummary by position.
  const index = bundle.threads.indexOf(thread);
  const graph = bundle.graphs[index];
  return graph ? { kind: "single_thread", graph, tree: null } : null;
}

/** Public demo data from `packages/contracts/fixtures`, used when no local store exists. */
export function fixtureDataset(reason: string): Dataset {
  const bundle = loadBundle();
  const source: DataSourceInfo = { kind: "fixtures", reason };
  const spansOf = (id: string) => bundle.spans.filter((span) => span.threadId === id);
  const findingsOf = (id: string) => bundle.findings.filter((f) => f.threadId === id);

  return {
    source,
    overview() {
      const threads = bundle.threads.map((thread) =>
        scoreThread(thread, spansOf(thread.threadId), findingsOf(thread.threadId), graphFor(bundle, thread)),
      );
      return { source, syntheticSeries: true, ...demoSeries(bundle.threads), threads };
    },
    thread(threadId) {
      const thread = bundle.threads.find((t) => t.threadId === threadId);
      if (!thread) return null;
      const owner = graphFor(bundle, thread);
      if (!owner) return null;
      const members = owner.tree ? owner.tree.threads.map((t) => t.threadId) : [threadId];
      const isRoot = owner.tree?.rootThreadId === threadId;
      return {
        thread,
        graphKind: owner.kind,
        graph: owner.graph,
        tree: owner.tree,
        spans: bundle.spans.filter((span) => members.includes(span.threadId)),
        eventEvidence: [],
        findings: bundle.findings.filter((f) => members.includes(f.threadId)),
        profiles: bundle.profiles,
        focusNodeIds: owner.tree && !isRoot ? threadNodeIds(owner.graph, threadId) : [],
        mermaid: graphIRToMermaid(owner.graph),
      };
    },
  };
}
