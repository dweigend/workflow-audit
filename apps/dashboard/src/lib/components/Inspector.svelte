<script lang="ts">
  import type { AuditFinding, GraphIR, GraphNode, NormalizedSpan, PolicyProfile } from "@workflow-audit/contracts";
  import { resolveEvidence, type EventEvidence } from "#lib/evidence.ts";
  import { kindIcon } from "#lib/icons.ts";
  import { kindLabel, severityStatus } from "#lib/graph/node-meta.ts";
  import type { ThreadInfo, TransferSummary } from "#lib/graph/view.ts";
  import { formatTokens, tokenSplit } from "#lib/metrics.ts";
  import EvidenceItem from "./EvidenceItem.svelte";
  import Icon from "./Icon.svelte";
  import ModelBadge from "./ModelBadge.svelte";
  import ReviewProfile from "./ReviewProfile.svelte";
  import StatusTag from "./StatusTag.svelte";
  import TokenBar from "./TokenBar.svelte";

  interface Props {
    node: GraphNode;
    graph: GraphIR;
    spans: NormalizedSpan[];
    eventEvidence: EventEvidence[];
    profiles: PolicyProfile[];
    findings: AuditFinding[];
    thread: ThreadInfo | null;
    transfers: TransferSummary | null;
    expanded: Set<string>;
    ontoggleloop: (id: string) => void;
  }
  let { node, graph, spans, eventEvidence, profiles, findings, thread, transfers, expanded, ontoggleloop }: Props = $props();

  const span = $derived("spanId" in node && node.spanId ? spans.find((s) => s.id === node.spanId) : undefined);
  const tokens = $derived(tokenSplit(span?.tokenUsage) ?? thread?.tokens ?? null);
  const threadFindings = $derived(thread ? findings.filter((f) => f.threadId === thread.threadId) : []);
  const refs = $derived("evidenceRefs" in node ? (node.evidenceRefs ?? []) : []);
  const evidence = $derived(resolveEvidence(refs, spans, eventEvidence));
  const deltaEdges = $derived(
    graph.edges.filter((e) => (e.from === node.id || e.to === node.id) && e.contextDeltaTokens !== undefined),
  );
</script>

<section class="space-y-3 p-3" aria-label="Node inspector">
  <header class="flex min-w-0 items-start gap-2">
    <Icon name={kindIcon[node.kind]} size={16} class="mt-0.5 text-text-2" label={kindLabel(node.kind)} />
    <div class="min-w-0">
      <h2 class="text-[14px] leading-snug font-semibold break-words">{thread?.title ?? node.label}</h2>
      <div class="num truncate text-[11px] text-text-3">{kindLabel(node.kind)} · {node.id}</div>
    </div>
  </header>

  {#if span}
    <div class="space-y-2">
      <div class="num text-[11px] text-text-3">{span.kind}{span.durationMs !== undefined ? ` · ${span.durationMs} ms` : ""} · {span.id}</div>
      {#if node.kind === "llm" || span.requestedModel || span.executedModel}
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
  {:else if node.kind === "llm"}
    <ModelBadge requested={undefined} executed={undefined} />
  {/if}

  {#if node.kind === "loop_cluster"}
    <div class="flex items-center justify-between gap-2">
      <p class="num text-[12px] text-text-2">×{node.iterationCount} · {node.memberIds?.join(", ") || "no members"}</p>
      <button class="ctl" aria-expanded={expanded.has(node.id)} onclick={() => ontoggleloop(node.id)}>
        <Icon name={expanded.has(node.id) ? "collapse" : "expand"} size={14} />{expanded.has(node.id) ? "Collapse" : "Expand"}
      </button>
    </div>
  {:else if node.kind === "council_seat"}
    <ReviewProfile profile={node.profile} {profiles} verdict={node.verdict} revision={node.revision} score={node.score} />
  {:else if node.kind === "review_interview"}
    <dl class="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1 text-[12.5px]">
      <dt class="text-text-3">Question</dt><dd>{node.question}</dd>
      <dt class="text-text-3">Decision</dt><dd>{node.userDecision}</dd>
      <dt class="text-text-3">Follow-up</dt><dd>{node.followUpTask}</dd>
    </dl>
  {:else if node.kind === "delegate" || node.kind === "orchestrator"}
    {#if thread}
      <p class="num text-[12px] text-text-2">{thread.harness ?? "unknown harness"} · {thread.spanCount} spans{thread.startedAtMs !== null ? ` · ${new Date(thread.startedAtMs).toISOString().slice(0, 16).replace("T", " ")}` : ""}</p>
      {#if tokens}<TokenBar {tokens} />{/if}
    {/if}
    <a class="num inline-flex max-w-full items-center gap-1.5 text-[12px] break-all text-select hover:underline" href={`/threads/${encodeURIComponent(node.threadId)}`}>
      {node.threadId}{#if node.kind === "delegate" && node.role}<span class="text-text-3">· {node.role}</span>{/if}
    </a>
    {#if threadFindings.length}
      <ul class="space-y-1.5" aria-label="Findings for this thread">
        {#each threadFindings as finding (finding.id)}
          <li class="space-y-0.5 text-[12.5px]">
            <div class="flex items-center gap-2"><StatusTag status={severityStatus(finding.severity)} text={finding.severity} iconOnly /><span class="num truncate text-[11px] text-text-3">{finding.ruleId}</span></div>
            <p class="leading-snug">{finding.message}</p>
          </li>
        {/each}
      </ul>
    {/if}
    {#if transfers?.events.length}
      <details class="text-[12px]">
        <summary class="num cursor-pointer text-text-2">⇄ {transfers.events.length} context transfers{#if transfers.deltaTokens !== null} · Δ {formatTokens(transfers.deltaTokens)}{/if}</summary>
        <ul class="num mt-1 space-y-0.5 text-[11.5px] text-text-2" aria-label="Folded context transfers">
          {#each transfers.events as event (event.id)}
            <li class="truncate" title={`${event.fromThreadId} → ${event.toThreadId}`}>
              {event.fromThreadId === node.threadId ? "out →" : "in ←"} {event.fromThreadId === node.threadId ? event.toThreadId : event.fromThreadId}{#if event.contextDeltaTokens !== undefined} <span class="text-text-1">Δ {event.contextDeltaTokens}</span>{/if}
            </li>
          {/each}
        </ul>
      </details>
    {/if}
  {:else if node.kind === "context_transfer" || node.kind === "handoff"}
    <p class="num text-[12px] text-text-2">{node.fromThreadId} → {node.toThreadId}{#if node.kind === "context_transfer" && node.contextDeltaTokens !== undefined} · Δ {node.contextDeltaTokens} tok{/if}</p>
  {:else if node.kind === "skill_load"}
    <p class="num text-[12px] text-text-2">{node.artifactId}</p>
  {/if}

  {#if deltaEdges.length}
    <ul class="num space-y-0.5 text-[11.5px] text-text-2" aria-label="Context change per edge (tokens)">
      {#each deltaEdges as edge, index (index)}
        <li>{edge.from} → {edge.to} <span class="text-text-1">Δ {edge.contextDeltaTokens}</span></li>
      {/each}
    </ul>
  {/if}

  {#if evidence.length}
    <ul class="space-y-1" aria-label="Evidence">
      {#each evidence as item (`${item.ref.threadId}/${item.ref.evidenceId}`)}<EvidenceItem {item} />{/each}
    </ul>
  {/if}
</section>
