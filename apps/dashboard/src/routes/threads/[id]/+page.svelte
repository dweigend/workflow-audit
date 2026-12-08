<script lang="ts">
  import { graphIRToMermaid } from "@workflow-audit/contracts";
  import { SvelteSet } from "svelte/reactivity";
  import EvidenceItem from "#lib/components/EvidenceItem.svelte";
  import EvidenceList from "#lib/components/EvidenceList.svelte";
  import GraphCanvas from "#lib/components/GraphCanvas.svelte";
  import Inspector from "#lib/components/Inspector.svelte";
  import ReviewProfile from "#lib/components/ReviewProfile.svelte";
  import SourceBadge from "#lib/components/SourceBadge.svelte";
  import { resolveEvidence } from "#lib/evidence.ts";
  import type { PageProps } from "./$types";

  let { data }: PageProps = $props();
  const detail = $derived(data.detail);

  const expanded = new SvelteSet<string>();
  let selectedId = $state<string | null>(null);
  let copyStatus = $state("");

  const loops = $derived(detail.graph.nodes.filter((n) => n.kind === "loop_cluster"));
  const hidden = $derived(
    new Set(loops.filter((l) => !expanded.has(l.id)).flatMap((l) => l.memberIds ?? [])),
  );
  const selected = $derived(detail.graph.nodes.find((n) => n.id === selectedId) ?? null);
  const mermaid = $derived(graphIRToMermaid(detail.graph));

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
      await navigator.clipboard.writeText(mermaid);
      copyStatus = `copied ${new TextEncoder().encode(mermaid).length} bytes`;
    } catch {
      copyStatus = "clipboard unavailable";
    }
  }
</script>

<svelte:head><title>{detail.thread.title ?? detail.thread.threadId} · Workflow Audit</title></svelte:head>

<div class="flex flex-col gap-3">
  <header class="flex flex-wrap items-end justify-between gap-3 border-b border-line-strong pb-3">
    <div class="min-w-0">
      <a href="/" class="num text-[11px] text-text-3 hover:underline">← overview</a>
      <div class="eyebrow mt-1">{detail.graphKind === "orchestration_tree" ? "orchestration tree" : "single thread"} · {detail.thread.harness}</div>
      <h1 class="truncate text-[22px] font-semibold">{detail.thread.title ?? detail.thread.threadId}</h1>
      <div class="num text-[11px] text-text-3">{detail.thread.threadId} · {detail.thread.spanCount} spans · {detail.graph.nodes.length} nodes</div>
    </div>
    <div class="flex flex-wrap items-center gap-2">
      <SourceBadge source={detail.source} />
      <button class="btn" onclick={copyMermaid} title={mermaid}>Copy Mermaid</button>
      {#if detail.deepLink}<a class="btn" href={detail.deepLink}>Open in harness ↗</a>{/if}
      <span class="num text-[11px] text-text-3" role="status">{copyStatus}</span>
    </div>
  </header>

  <div class="grid gap-3 lg:grid-cols-[minmax(0,1fr)_360px]">
    <div class="panel h-[58vh] min-h-[380px] lg:h-[calc(100vh-180px)]">
      <GraphCanvas ir={detail.graph} spans={detail.spans} focus={detail.focusNodeIds} {expanded} {selectedId} ontoggleloop={toggleLoop} onselect={select} />
    </div>

    <aside class="flex min-w-0 flex-col gap-3 lg:max-h-[calc(100vh-180px)] lg:overflow-y-auto">
      <div class="panel">
        {#if selected}
          <Inspector node={selected} graph={detail.graph} spans={detail.spans} profiles={detail.profiles} {expanded} ontoggleloop={toggleLoop} />
        {:else}
          <section class="space-y-3 p-3" aria-label="Thread evidence">
            <p class="text-[12.5px] text-text-2">Select a node in the canvas or the list below to inspect its evidence.</p>
            {#if detail.findings.length}
              <div>
                <div class="eyebrow mb-1">findings ({detail.findings.length})</div>
                {#each detail.findings as finding (finding.id)}
                  <div class="mb-2 text-[12.5px]">
                    <span class="num text-[10.5px] uppercase" class:text-warn={finding.severity === "warning"} class:text-crit={finding.severity === "error"}>{finding.severity === "error" ? "✕" : finding.severity === "warning" ? "▲" : "•"} {finding.severity}</span>
                    <span class="num text-[10.5px] text-text-3">{finding.ruleId}</span>
                    <p>{finding.message}</p>
                    <ul class="mt-1 space-y-1">{#each resolveEvidence(finding.evidenceRefs, detail.spans) as item (item.ref.evidenceId)}<EvidenceItem {item} />{/each}</ul>
                  </div>
                {/each}
              </div>
            {/if}
            {#each detail.tree?.reviews ?? [] as review, index (index)}
              <div>
                <div class="eyebrow mb-1">review record {index + 1}</div>
                <ReviewProfile profile={review.profile} profiles={detail.profiles} verdict={review.verdict} revision={review.revision} expectedHeadSha={review.expectedHeadSha} />
                <ul class="mt-1 space-y-1">{#each resolveEvidence(review.evidenceRefs, detail.spans) as item (`${item.ref.threadId}/${item.ref.evidenceId}`)}<EvidenceItem {item} />{/each}</ul>
              </div>
            {/each}
            {#each detail.tree?.technicalStops ?? [] as stop, index (index)}
              <p class="text-[12.5px]"><span class="num text-warn">▲ technical stop</span> {stop.threadId}: {stop.reason}</p>
            {/each}
          </section>
        {/if}
      </div>
      <div class="panel">
        <h2 class="eyebrow border-b border-line px-3 py-2">evidence list · ↑↓ to move</h2>
        <EvidenceList nodes={detail.graph.nodes} {selectedId} {hidden} onselect={select} />
      </div>
    </aside>
  </div>
</div>
