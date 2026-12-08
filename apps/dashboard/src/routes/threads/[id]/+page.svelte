<script lang="ts">
  import { SvelteSet } from "svelte/reactivity";
  import EvidenceItem from "#lib/components/EvidenceItem.svelte";
  import EvidenceList from "#lib/components/EvidenceList.svelte";
  import GraphCanvas from "#lib/components/GraphCanvas.svelte";
  import Icon from "#lib/components/Icon.svelte";
  import Inspector from "#lib/components/Inspector.svelte";
  import ReviewProfile from "#lib/components/ReviewProfile.svelte";
  import StatusTag from "#lib/components/StatusTag.svelte";
  import TopBar from "#lib/components/TopBar.svelte";
  import { resolveEvidence, type ResolvedEvidence } from "#lib/evidence.ts";
  import type { Status } from "#lib/graph/node-meta.ts";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();
  const detail = $derived(data.detail);

  const expanded = new SvelteSet<string>();
  let selectedId = $state<string | null>(null);
  let copied = $state<"idle" | "done" | "failed">("idle");

  const loops = $derived(detail.graph.nodes.filter((n) => n.kind === "loop_cluster"));
  const hidden = $derived(new Set(loops.filter((l) => !expanded.has(l.id)).flatMap((l) => l.memberIds ?? [])));
  const selected = $derived(detail.graph.nodes.find((n) => n.id === selectedId) ?? null);
  const severity: Record<string, Status> = { error: "crit", warning: "warn", info: "neutral" };

  function toggleLoop(id: string) {
    if (expanded.has(id)) expanded.delete(id);
    else expanded.add(id);
  }

  function select(id: string | null) {
    selectedId = id;
    // Picking a hidden member from the list expands its loop so the canvas can show it.
    const owner = loops.find((l) => id && l.memberIds?.includes(id));
    if (owner && !expanded.has(owner.id)) expanded.add(owner.id);
  }

  async function copyMermaid() {
    try {
      await navigator.clipboard.writeText(detail.mermaid);
      copied = "done";
    } catch {
      copied = "failed";
    }
    setTimeout(() => (copied = "idle"), 1600);
  }
</script>

{#snippet evidence(items: ResolvedEvidence[])}
  {@const unresolved = items.filter((item) => !item.evidence).length}
  <ul class="space-y-1">
    {#each items.filter((item) => item.evidence) as item (`${item.ref.threadId}/${item.ref.evidenceId}`)}<EvidenceItem {item} />{/each}
  </ul>
  {#if unresolved}
    <p class="num flex items-center gap-1 text-[11px] text-text-3" title={items.filter((item) => !item.evidence).map((item) => item.ref.evidenceId).join("\n")}>
      <StatusTag status="warn" text="unresolved" iconOnly />{unresolved} unresolved evidence
    </p>
  {/if}
{/snippet}

<svelte:head><title>{detail.thread.title ?? detail.thread.threadId} · Workflow Audit</title></svelte:head>

<TopBar source={detail.source} back>
  <div class="min-w-0 flex-1">
    <h1 class="truncate text-[13px] leading-tight font-semibold" title={detail.thread.title ?? detail.thread.threadId}>{detail.thread.title ?? detail.thread.threadId}</h1>
    <p class="num truncate text-[11px] leading-tight text-text-3" title={detail.thread.threadId}>
      {detail.thread.harness} · {detail.graphKind === "orchestration_tree" ? "tree" : "thread"} · {detail.thread.spanCount} spans · {detail.graph.nodes.length} nodes
    </p>
  </div>
  <button class="icon-btn" onclick={copyMermaid} title={copied === "failed" ? "Clipboard unavailable" : "Copy Mermaid"} aria-label="Copy Mermaid">
    <Icon name={copied === "done" ? "check" : copied === "failed" ? "crit" : "copy"} size={15} class={copied === "done" ? "text-ok" : copied === "failed" ? "text-crit" : ""} />
  </button>
  <span class="sr-only" role="status">{copied === "done" ? "Mermaid copied" : copied === "failed" ? "Clipboard unavailable" : ""}</span>
  {#if detail.deepLink}
    <a class="icon-btn" href={detail.deepLink} title="Open in harness" aria-label="Open in harness"><Icon name="external" size={15} /></a>
  {/if}
</TopBar>

<main id="main" class="grid min-h-0 flex-1 lg:h-[calc(100dvh-44px)] lg:grid-cols-[minmax(0,1fr)_340px]">
  <div class="h-[68dvh] min-h-0 lg:h-full">
    <GraphCanvas ir={detail.graph} spans={detail.spans} focus={detail.focusNodeIds} {expanded} {selectedId} ontoggleloop={toggleLoop} onselect={select} />
  </div>

  <aside class="flex min-h-0 min-w-0 flex-col overflow-x-hidden border-t border-line bg-surface-1 lg:overflow-y-auto lg:border-t-0 lg:border-l">
    {#if selected}
      <Inspector node={selected} graph={detail.graph} spans={detail.spans} eventEvidence={detail.eventEvidence} profiles={detail.profiles} {expanded} ontoggleloop={toggleLoop} />
    {:else if detail.findings.length || detail.tree?.reviews?.length || detail.tree?.technicalStops?.length}
      <section class="space-y-2 p-3" aria-label="Findings and reviews">
        {#each detail.findings as finding (finding.id)}
          <div class="space-y-1 text-[12.5px]">
            <div class="flex items-center gap-2">
              <StatusTag status={severity[finding.severity] ?? "neutral"} text={finding.severity} iconOnly />
              <span class="num truncate text-[11px] text-text-3">{finding.ruleId}</span>
            </div>
            <p class="leading-snug">{finding.message}</p>
            {@render evidence(resolveEvidence(finding.evidenceRefs, detail.spans, detail.eventEvidence))}
          </div>
        {/each}
        {#each detail.tree?.reviews ?? [] as review, index (index)}
          <div class="space-y-1.5">
            <ReviewProfile profile={review.profile} profiles={detail.profiles} verdict={review.verdict} revision={review.revision} expectedHeadSha={review.expectedHeadSha} />
            {@render evidence(resolveEvidence(review.evidenceRefs, detail.spans, detail.eventEvidence))}
          </div>
        {/each}
        {#each detail.tree?.technicalStops ?? [] as stop, index (index)}
          <p class="flex items-start gap-1.5 text-[12.5px]"><StatusTag status="warn" text="technical stop" iconOnly /><span><span class="num text-text-3">{stop.threadId}</span> {stop.reason}</span></p>
        {/each}
      </section>
    {/if}
    <section class="border-t border-line first:border-t-0" aria-labelledby="nodes-title">
      <h2 id="nodes-title" class="flex items-center gap-2 px-3 pt-2.5 pb-1 text-[12px] font-medium text-text-2">
        Nodes <span class="num text-[11px] font-normal text-text-3">{detail.graph.nodes.length}</span>
      </h2>
      <EvidenceList nodes={detail.graph.nodes} {selectedId} {hidden} onselect={select} />
    </section>
  </aside>
</main>
