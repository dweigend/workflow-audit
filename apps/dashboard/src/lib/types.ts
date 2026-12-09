import type { AuditFinding, GraphIR, NormalizedSpan, OrchestrationTree, PolicyProfile, ThreadSummary } from "@workflow-audit/contracts";
import type { EventEvidence } from "./evidence";
import type { TokenSplit } from "./metrics";

export type DataSourceInfo =
  | { kind: "sqlite"; runId: string }
  | { kind: "fixtures"; reason: string };

export type GraphKind = "single_thread" | "orchestration_tree";

export interface ThreadRow {
  threadId: string;
  title: string;
  harness: string;
  startedAtMs: number;
  findingCount: number;
  hasGraph: boolean;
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
  threads(): ThreadRow[];
  threadTokens(threadId: string): TokenSplit;
  thread(threadId: string): Omit<ThreadDetail, "deepLink" | "source"> | null;
}
