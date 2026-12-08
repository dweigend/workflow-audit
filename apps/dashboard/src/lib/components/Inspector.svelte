<script lang="ts">
  import type { GraphIR, GraphNode, NormalizedSpan, PolicyProfile } from "@workflow-audit/contracts";
  import { resolveEvidence } from "#lib/evidence.ts";
  import { kindGlyph, kindLabel } from "#lib/graph/node-meta.ts";
  import { tokenSplit } from "#lib/metrics.ts";
  import EvidenceItem from "./EvidenceItem.svelte";
  import ModelBadge from "./ModelBadge.svelte";
  import ReviewProfile from "./ReviewProfile.svelte";
  import TokenBar from "./TokenBar.svelte";

  interface Props {
    node: GraphNode;
    graph: GraphIR;
    spans: NormalizedSpan[];
    profiles: PolicyProfile[];
    expanded: Set<string>;
    ontoggleloop: (id: string) => void;
  }
  let { node, graph, spans, profiles, expanded, ontoggleloop }: Props = $props();

  const span = $derived("spanId" in node && node.spanId ? spans.find((s) => s.id === node.spanId) : undefined);
  const tokens = $derived(tokenSplit(span?.tokenUsage));
  const refs = $derived("evidenceRefs" in node ? (node.evidenceRefs ?? []) : []);
  const evidence = $derived(resolveEvidence(refs, spans));
  const deltaEdges = $derived(
    graph.edges.filter((e) => (e.from === node.id || e.to === node.id) && e.contextDeltaTokens !== undefined),
  );
</script>

<section class="space-y-3 p-3" aria-label="Evidence inspector">
  <header>
    <div class="eyebrow flex items-center gap-1.5"><span aria-hidden="true">{kindGlyph(node.kind)}</span>{kindLabel(node.kind)}</div>
    <h2 class="text-[15px] font-semibold">{node.label}</h2>
    <div class="num text-[11px] text-text-3">node {node.id}</div>
  </header>

  {#if span}
    <div class="space-y-1.5">
      <div class="num text-[11px] text-text-2">span {span.id} · {span.kind}{span.durationMs !== undefined ? ` · ${span.durationMs} ms` : ""}</div>
      {#if span.requestedModel || span.executedModel}
        <ModelBadge requested={span.requestedModel} executed={span.executedModel} />
      {/if}
      {#if tokens}<TokenBar {tokens} />{/if}
      {#if span.evidence.length}
        <ul class="space-y-1">
          {#each resolveEvidence(span.evidence.map((e) => ({ threadId: span.threadId, evidenceId: e.id })), spans) as item (item.ref.evidenceId)}
            <EvidenceItem {item} />
          {/each}
        </ul>
      {/if}
    </div>
  {/if}

  {#if node.kind === "loop_cluster"}
    <p class="num text-[12px]">×{node.iterationCount} iterations · members: {node.memberIds?.join(", ") || "none"}</p>
    <button class="btn" aria-expanded={expanded.has(node.id)} onclick={() => ontoggleloop(node.id)}>
      {expanded.has(node.id) ? "Collapse loop" : "Expand loop"}
    </button>
  {:else if node.kind === "council_seat"}
    <ReviewProfile profile={node.profile} {profiles} verdict={node.verdict} revision={node.revision} score={node.score} />
  {:else if node.kind === "review_interview"}
    <dl class="space-y-1.5 text-[12.5px]">
      <div><dt class="eyebrow">question</dt><dd>{node.question}</dd></div>
      <div><dt class="eyebrow">user decision</dt><dd>{node.userDecision}</dd></div>
      <div><dt class="eyebrow">follow-up task</dt><dd>{node.followUpTask}</dd></div>
    </dl>
  {:else if node.kind === "delegate" || node.kind === "orchestrator"}
    <p class="text-[12.5px]">
      thread <a class="num underline" href={`/threads/${encodeURIComponent(node.threadId)}`}>{node.threadId}</a>
      {#if node.kind === "delegate" && node.role}<span class="text-text-2"> · role {node.role}</span>{/if}
    </p>
  {:else if node.kind === "context_transfer" || node.kind === "handoff"}
    <p class="num text-[12px]">{node.fromThreadId} → {node.toThreadId}</p>
    {#if node.kind === "context_transfer" && node.contextDeltaTokens !== undefined}
      <p class="num text-[12px]">context change: {node.contextDeltaTokens} tokens</p>
    {/if}
  {:else if node.kind === "skill_load"}
    <p class="num text-[12px]">artifact {node.artifactId}</p>
  {/if}

  {#if deltaEdges.length}
    <div>
      <div class="eyebrow">edge context change (tokens; edge width ∝ log |Δ|)</div>
      <ul class="num text-[11.5px]">
        {#each deltaEdges as edge (`${edge.from}-${edge.to}`)}
          <li>{edge.from} → {edge.to}: {edge.contextDeltaTokens} tokens</li>
        {/each}
      </ul>
    </div>
  {/if}

  {#if evidence.length}
    <div>
      <div class="eyebrow mb-1">evidence ({evidence.length})</div>
      <ul class="space-y-1">
        {#each evidence as item (`${item.ref.threadId}/${item.ref.evidenceId}`)}<EvidenceItem {item} />{/each}
      </ul>
    </div>
  {/if}
</section>
