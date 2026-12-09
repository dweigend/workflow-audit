<script lang="ts">
  import EvidenceItem from "#lib/components/EvidenceItem.svelte";
  import EvidenceList from "#lib/components/EvidenceList.svelte";
  import GraphCanvas from "#lib/components/GraphCanvas.svelte";
  import Icon from "#lib/components/Icon.svelte";
  import Inspector from "#lib/components/Inspector.svelte";
  import ReviewProfile from "#lib/components/ReviewProfile.svelte";
  import StatusTag from "#lib/components/StatusTag.svelte";
  import TopBar from "#lib/components/TopBar.svelte";
  import type { PageProps } from "./$types";
  import { ThreadView } from "./_view.svelte.js";

  let { data }: PageProps = $props();
  const view = new ThreadView(() => data.detail);
</script>

{#snippet evidence(list: ThreadView["findings"][number]["evidence"])}
  <ul class="space-y-1">
    {#each list.items as item (item.key)}<EvidenceItem {item} />{/each}
  </ul>
  {#if list.missingCount}
    <p class="num flex items-center gap-1 text-[11px] text-text-3" title={list.missingIds}>
      <StatusTag status="warn" text="unresolved" iconOnly />{list.missingCount} unresolved evidence
    </p>
  {/if}
{/snippet}

{#snippet controls()}
  {#if view.transferCount}
    <button class="ctl num border-line" aria-pressed={view.showTransfers} onclick={view.toggleTransfers}
      title={view.showTransfers ? "Fold context transfers into their threads" : "Show context transfer nodes"}>
      ⇄ Transfers ({view.transferCount})
    </button>
  {/if}
  {#if view.canFilterFindings}
    <button class="ctl num border-line" aria-pressed={view.findingsOnly} onclick={view.toggleFindings} title="Show only threads with findings and their ancestors">
      <Icon name="warn" size={13} />Findings
    </button>
  {/if}
  {@render copyButton()}
  {#if view.detail.deepLink}
    <a class="icon-btn" href={view.detail.deepLink} title="Open in harness" aria-label="Open in harness"><Icon name="external" size={15} /></a>
  {/if}
{/snippet}

{#snippet copyButton()}
  <button class="icon-btn" onclick={view.copyMermaid} title={view.copyFailed ? "Clipboard unavailable" : "Copy Mermaid"} aria-label="Copy Mermaid">
    {#if view.copyDone}<Icon name="check" size={15} class="text-ok" />
    {:else if view.copyFailed}<Icon name="crit" size={15} class="text-crit" />
    {:else}<Icon name="copy" size={15} />{/if}
  </button>
  <span class="sr-only" role="status">{#if view.copyDone}Mermaid copied{:else if view.copyFailed}Clipboard unavailable{/if}</span>
{/snippet}

{#snippet findingsAndReviews()}
  <section class="space-y-2 p-3" aria-label="Findings and reviews">
    {#each view.findings as finding (finding.id)}
      <div class="space-y-1 text-[12.5px]">
        <div class="flex items-center gap-2">
          <StatusTag status={finding.status} text={finding.severity} iconOnly />
          <span class="num truncate text-[11px] text-text-3">{finding.ruleId}</span>
        </div>
        <p class="leading-snug">{finding.message}</p>
        {@render evidence(finding.evidence)}
      </div>
    {/each}
    {#each view.reviewRows as review (review.index)}
      <div class="space-y-1.5">
        <ReviewProfile profile={review.profile} profiles={view.detail.profiles} verdict={review.verdict} revision={review.revision} expectedHeadSha={review.expectedHeadSha} />
        {@render evidence(review.evidence)}
      </div>
    {/each}
    {#each view.stops as stop, index (index)}
      <p class="flex items-start gap-1.5 text-[12.5px]"><StatusTag status="warn" text="technical stop" iconOnly /><span><span class="num text-text-3">{stop.threadId}</span> {stop.reason}</span></p>
    {/each}
  </section>
{/snippet}

<svelte:head><title>{view.title} · Workflow Audit</title></svelte:head>

<TopBar source={view.detail.source} back>
  <div class="min-w-0 flex-1">
    <h1 class="truncate text-[13px] leading-tight font-semibold" title={view.title}>{view.title}</h1>
    <p class="num truncate text-[11px] leading-tight text-text-3" title={view.detail.thread.threadId}>
      {view.detail.thread.harness} · {#if view.isTree}tree{:else}thread{/if} · {view.detail.thread.spanCount} spans · {#if view.filtered}{view.nodeCount} / {/if}{view.totalNodes} nodes
    </p>
  </div>
  {@render controls()}
</TopBar>

<main id="main" class="thread-layout">
  <div class="thread-canvas">
    <GraphCanvas ir={view.graph} spans={view.detail.spans} focus={view.detail.focusNodeIds} expanded={view.expanded} selectedId={view.selectedId} threads={view.threads} transfers={view.transfers} grid={view.grid} ontoggleloop={view.toggleLoop} onselect={view.select} />
  </div>

  <aside class="thread-inspector">
    {#if view.selected}
      <Inspector node={view.selected} graph={view.detail.graph} spans={view.detail.spans} eventEvidence={view.detail.eventEvidence} profiles={view.detail.profiles} findings={view.detail.findings} thread={view.selectedThread} transfers={view.selectedTransfers} expanded={view.expanded} ontoggleloop={view.toggleLoop} />
    {:else if view.hasFindingsOrReviews}
      {@render findingsAndReviews()}
    {/if}
    <section class="border-t border-line first:border-t-0" aria-labelledby="nodes-title">
      <h2 id="nodes-title" class="flex items-center gap-2 px-3 pt-2.5 pb-1 text-[12px] font-medium text-text-2">
        Nodes <span class="num text-[11px] font-normal text-text-3">{view.nodeCount}</span>
      </h2>
      <EvidenceList nodes={view.graph.nodes} selectedId={view.selectedId} hidden={view.hidden} threads={view.threads} onselect={view.select} />
    </section>
  </aside>
</main>
