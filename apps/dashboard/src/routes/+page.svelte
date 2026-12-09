<script lang="ts">
  import Icon from "#lib/components/Icon.svelte";
  import { Dashboard } from "./_insights/dashboard.svelte.ts";
  import ForensicsDrawer from "./_insights/ForensicsDrawer.svelte";
  import Segmented from "./_insights/Segmented.svelte";
  import V1Review from "./_insights/V1Review.svelte";
  import V2Context from "./_insights/V2Context.svelte";
  import V3Lanes from "./_insights/V3Lanes.svelte";
  import V4Explorer from "./_insights/V4Explorer.svelte";

  const view = new Dashboard();
  const labels = { v1: "V1 Review-Wirkung", v2: "V2 Kontext & Pareto", v3: "V3 Branch- & Worktree-Lanes", v4: "V4 Explorer & Funnel" } as const;
</script>

<svelte:head><title>{labels[view.id]} · Workflow Audit</title></svelte:head>

{#snippet tab(id: keyof typeof labels)}
  <button class="inline-flex cursor-pointer items-center border-b-2 border-transparent px-[8px] text-[12px] font-medium whitespace-nowrap text-text-2 hover:text-text-1 focus-visible:outline-offset-[-2px] aria-[current=page]:border-select aria-[current=page]:text-text-1"
    aria-current={view.id === id ? "page" : undefined} onclick={() => view.selectView(id)}>{labels[id]}</button>
{/snippet}
{#snippet filter(field: typeof view.project, label: string, all: string)}
  <select class="num h-[26px] max-w-[136px] border border-line bg-surface-0 px-[6px] text-[11.5px] text-text-2 data-[active=true]:border-select data-[active=true]:text-text-1"
    aria-label={label} value={field.current} onchange={field.change} data-active={!!field.current}>
    <option value="">{all}</option>
    {#each field.options as option (option.value)}<option value={option.value}>{option.label}</option>{/each}
  </select>
{/snippet}

<header class="sticky top-0 z-30 flex min-h-11 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-line bg-surface-0/95 px-3 py-1 backdrop-blur-sm lg:px-4">
  <a href="/" class="grid size-6 shrink-0 place-items-center bg-select text-surface-0" aria-label="Workflow Audit" title="Workflow Audit"><Icon name="activity" size={14} /></a>
  <nav class="flex min-w-0 max-w-full items-stretch self-stretch overflow-x-auto" aria-label="Ansichten">
    {@render tab("v1")}{@render tab("v2")}{@render tab("v3")}{@render tab("v4")}
    <a class="ml-[6px] inline-flex items-center border-b-2 border-transparent border-l border-l-line px-[8px] text-[11.5px] whitespace-nowrap text-text-3 hover:text-text-1 focus-visible:outline-offset-[-2px]" href="/graph" title="Bisherige Orchestrierungs-Übersicht">Graph</a>
  </nav>
  <div class="ml-auto flex flex-wrap items-center gap-1" role="group" aria-label="Filter">
    <Segmented label="Zeitfenster" value={view.window} onchange={view.selectWindow}
      options={[{ value: "7d", label: "7d" }, { value: "30d", label: "30d" }, { value: "90d", label: "90d" }, { value: "all", label: "all" }]} />
    {@render filter(view.project, "Projekt", "Alle Projekte")}
    {@render filter(view.harness, "Harness", "Alle Harnesses")}
    {@render filter(view.model, "Modell", "Alle Modelle")}
    <Segmented label="Mindest-Stichprobe" value={view.sample} onchange={view.selectSample}
      options={[{ value: "focus", label: "n>5" }, { value: "all", label: "alle" }]} />
    {#if view.fixture}
      <span class="num flex items-center gap-1.5 pl-1 text-[11px] text-warn" title="Demo-Fixtures · {view.fixture.reason}"><Icon name="flask" size={14} />demo</span>
    {:else}
      <span class="num flex items-center gap-1.5 pl-1 text-[11px]" class:text-ok={view.live} title="Lokaler Store, read-only"><Icon name="database" size={14} />lokal</span>
    {/if}
  </div>
</header>

<main id="main" class="relative mx-auto flex w-full max-w-[1680px] flex-1 flex-col gap-3 p-3 lg:p-4" aria-busy={view.loading}>
  {#if view.error}
    <p class="border border-crit bg-crit-soft p-3 text-crit">Insights konnten nicht geladen werden: {view.error}</p>
  {:else if view.data}
    {#if view.loading}<div class="absolute top-0 right-0 left-0 h-px animate-pulse bg-select" aria-hidden="true"></div>{/if}
    <div class:opacity-60={view.loading} class="transition-opacity">
      {#if view.id === "v1"}<V1Review data={view.data.v1ReviewImpact} focus={view.focus} onopen={view.open} />
      {:else if view.id === "v2"}<V2Context data={view.data.v2ContextPareto} harnesses={view.harnesses} onopen={view.open} />
      {:else if view.id === "v3"}<V3Lanes data={view.data.v3WorktreeLanes} windowStartMs={view.data.windowStartMs} windowEndMs={view.data.windowEndMs} onopen={view.open} />
      {:else}<V4Explorer data={view.data.v4Explorer} focus={view.focus} onopen={view.open} onfilter={view.set} />{/if}
    </div>
  {:else}
    <div class="grid gap-3"><div class="h-72 animate-pulse bg-surface-1"></div><div class="h-56 animate-pulse bg-surface-1"></div></div>
  {/if}
</main>

{#if view.drawer}
  {#key view.drawer.key}<ForensicsDrawer threadIds={view.drawer.ids} onclose={view.close} />{/key}
{/if}
