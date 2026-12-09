import type { EvidenceRef } from "@workflow-audit/contracts";
import { SvelteSet } from "svelte/reactivity";
import { resolveEvidence } from "#lib/evidence.ts";
import { severityStatus } from "#lib/graph/node-meta.ts";
import { fanoutLimit, maxFanout } from "#lib/graph/trunk-grid.ts";
import { threadForNode, threadInfo, viewGraph } from "#lib/graph/view.ts";
import type { PageData } from "./$types";

export class ThreadView {
  #data: () => PageData["detail"];
  detail = $derived.by(() => this.#data());
  expanded = new SvelteSet<string>();
  selectedId = $state<string | null>(null);
  copied = $state<"idle" | "done" | "failed">("idle");
  #transfersPick = $state<boolean | null>(null);
  findingsOnly = $state(false);

  isTree = $derived(this.detail.graphKind === "orchestration_tree");
  showTransfers = $derived(this.#transfersPick ?? !this.isTree);
  transferCount = $derived(this.detail.graph.nodes.filter((node) => node.kind === "context_transfer").length);
  threads = $derived(threadInfo(this.detail.tree, this.detail.spans, this.detail.findings));
  #graphView = $derived(viewGraph(this.detail.graph, {
    fold: !this.showTransfers,
    findingsOnly: this.isTree && this.findingsOnly,
    threads: this.threads,
    rootThreadId: this.detail.tree?.rootThreadId,
  }));
  graph = $derived(this.#graphView.graph);
  transfers = $derived(this.#graphView.transfers);
  grid = $derived(this.isTree && !this.showTransfers && maxFanout(this.graph.edges) > fanoutLimit);

  title = $derived(this.detail.thread.title ?? this.detail.thread.threadId);
  nodeCount = $derived(this.graph.nodes.length);
  totalNodes = $derived(this.detail.graph.nodes.length);
  filtered = $derived(this.nodeCount !== this.totalNodes);
  canFilterFindings = $derived(this.isTree && this.detail.findings.length > 0);
  reviews = $derived(this.detail.tree?.reviews ?? []);
  stops = $derived(this.detail.tree?.technicalStops ?? []);
  hasFindingsOrReviews = $derived(this.detail.findings.length || this.reviews.length || this.stops.length);
  copyDone = $derived(this.copied === "done");
  copyFailed = $derived(this.copied === "failed");

  #loops = $derived(this.detail.graph.nodes.filter((node) => node.kind === "loop_cluster"));
  hidden = $derived(new Set(this.#loops.filter((loop) => !this.expanded.has(loop.id)).flatMap((loop) => loop.memberIds ?? [])));
  selected = $derived(this.detail.graph.nodes.find((node) => node.id === this.selectedId) ?? null);
  selectedThread = $derived(threadForNode(this.selected, this.threads));
  selectedTransfers = $derived(this.selected && (this.transfers.get(this.selected.id) ?? null));

  constructor(data: () => PageData["detail"]) {
    this.#data = data;
  }

  #evidence(refs: readonly EvidenceRef[]) {
    const items = resolveEvidence(refs, this.detail.spans, this.detail.eventEvidence);
    const missing = items.filter((item) => !item.evidence);
    return {
      items: items.filter((item) => item.evidence).map((item) => ({ ...item, key: `${item.ref.threadId}/${item.ref.evidenceId}` })),
      missingCount: missing.length,
      missingIds: missing.map((item) => item.ref.evidenceId).join("\n"),
    };
  }

  findings = $derived(this.detail.findings.map((finding) => ({
    ...finding, status: severityStatus(finding.severity), evidence: this.#evidence(finding.evidenceRefs),
  })));
  reviewRows = $derived(this.reviews.map((review, index) => ({
    ...review, index, evidence: this.#evidence(review.evidenceRefs),
  })));

  toggleTransfers = () => { this.#transfersPick = !this.showTransfers; };
  toggleFindings = () => { this.findingsOnly = !this.findingsOnly; };
  toggleLoop = (id: string) => {
    if (!this.expanded.delete(id)) this.expanded.add(id);
  };

  select = (id: string | null) => {
    this.selectedId = id;
    if (!id) return;
    // Picking a hidden member from the list opens its loop on the canvas.
    const owner = this.#loops.find((loop) => loop.memberIds?.includes(id));
    if (owner) this.expanded.add(owner.id);
  };

  copyMermaid = async () => {
    try {
      await navigator.clipboard.writeText(this.detail.mermaid);
      this.copied = "done";
    } catch {
      this.copied = "failed";
    }
    setTimeout(() => (this.copied = "idle"), 1600);
  };
}
