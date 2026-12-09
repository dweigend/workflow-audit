<script lang="ts">
  import { goto } from "$app/navigation";
  import { page } from "$app/state";
  import Icon from "#lib/components/Icon.svelte";
  import ForensicsDrawer from "#lib/components/insights/ForensicsDrawer.svelte";
  import Segmented from "#lib/components/insights/Segmented.svelte";
  import V1Review from "#lib/components/insights/V1Review.svelte";
  import V2Context from "#lib/components/insights/V2Context.svelte";
  import V3Lanes from "#lib/components/insights/V3Lanes.svelte";
  import V4Explorer from "#lib/components/insights/V4Explorer.svelte";
  import { insightWindows, type InsightsData, type InsightWindow } from "#lib/insights-types.ts";
  import { harnessName, modelName, unknownModel } from "#lib/insights/format.ts";

  const views = [
    { id: "v1", label: "V1 Review-Wirkung" },
    { id: "v2", label: "V2 Kontext & Pareto" },
    { id: "v3", label: "V3 Branch- & Worktree-Lanes" },
    { id: "v4", label: "V4 Explorer & Funnel" },
  ] as const;
  type ViewId = (typeof views)[number]["id"];

  const params = $derived(page.url.searchParams);
  const view = $derived<ViewId>(views.some((v) => v.id === params.get("view")) ? (params.get("view") as ViewId) : "v1");
  const windowValue = $derived<InsightWindow>(insightWindows.includes(params.get("window") as InsightWindow) ? (params.get("window") as InsightWindow) : "30d");
  const filters = $derived({ project: params.get("project"), harness: params.get("harness"), model: params.get("model") });
  /** Default view hides models and groups with n ≤ 5; `?n=alle` shows every row. */
  const focus = $derived(params.get("n") !== "alle");
  const query = $derived.by(() => {
    const q = new URLSearchParams({ window: windowValue });
    for (const [key, value] of Object.entries(filters)) if (value) q.set(key, value);
    return q.toString();
  });

  let result = $state<{ query: string; data: InsightsData } | null>(null);
  let error = $state<string | null>(null);
  let drawer = $state<{ ids: string[]; key: number } | null>(null);
  const known = { project: new Set<string>(), harness: new Set<string>(), model: new Map<string, number>() };
  let options = $state({ project: [] as string[], harness: [] as string[], model: [] as string[] });

  $effect(() => {
    const q = query;
    const controller = new AbortController();
    error = null;
    fetch(`/api/insights?${q}`, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error((await response.json()).message ?? `HTTP ${response.status}`);
        const data: InsightsData = await response.json();
        const counts = new Map<string, number>();
        for (const r of data.v4Explorer.records) {
          if (r.projectName) known.project.add(r.projectName);
          known.harness.add(r.harness);
          if (r.model) counts.set(r.model, (counts.get(r.model) ?? 0) + 1);
        }
        // Thread counts per model only mean something while no model filter narrows the cohort.
        for (const [model, n] of counts) if (!data.filters.model || !known.model.has(model)) known.model.set(model, n);
        options = {
          project: [...known.project].sort((a, b) => a.localeCompare(b)),
          harness: [...known.harness].sort(),
          model: [...known.model].filter(([m]) => !m.startsWith("<") && m !== unknownModel).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([m]) => m),
        };
        result = { query: q, data };
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted) error = e instanceof Error ? e.message : String(e);
      });
    return () => controller.abort();
  });

  const data = $derived(result?.data ?? null);
  const loading = $derived(!error && result?.query !== query);
  const harnesses = $derived(data ? [...new Set(data.v4Explorer.records.map((r) => r.harness))].sort() : []);
  const modelOptions = $derived(focus ? options.model.filter((m) => (known.model.get(m) ?? 0) > 5) : options.model);

  function setParam(key: string, value: string | null) {
    const next = new URL(page.url.href);
    if (value) next.searchParams.set(key, value);
    else next.searchParams.delete(key);
    goto(next, { replace: true });
  }

  function open(ids: string[]) {
    if (ids.length) drawer = { ids, key: (drawer?.key ?? 0) + 1 };
  }
</script>

<svelte:head><title>{views.find((v) => v.id === view)?.label} · Workflow Audit</title></svelte:head>

<header class="sticky top-0 z-30 flex min-h-11 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-line bg-surface-0/95 px-3 py-1 backdrop-blur-sm lg:px-4">
  <a href="/" class="grid size-6 shrink-0 place-items-center bg-select text-surface-0" aria-label="Workflow Audit" title="Workflow Audit"><Icon name="activity" size={14} /></a>
  <nav class="flex min-w-0 max-w-full items-stretch self-stretch overflow-x-auto" aria-label="Ansichten">
    {#each views as v (v.id)}
      <button class="tab" aria-current={view === v.id ? "page" : undefined} onclick={() => setParam("view", v.id === "v1" ? null : v.id)}>{v.label}</button>
    {/each}
    <a class="tab tab-quiet" href="/graph" title="Bisherige Orchestrierungs-Übersicht">Graph</a>
  </nav>
  <div class="ml-auto flex flex-wrap items-center gap-1" role="group" aria-label="Filter">
    <Segmented label="Zeitfenster" value={windowValue} onchange={(v) => setParam("window", v === "30d" ? null : v)} options={insightWindows.map((w) => ({ value: w, label: w }))} />
    {#each [
      { key: "project", label: "Projekt", all: "Alle Projekte", values: options.project, name: (v: string) => v },
      { key: "harness", label: "Harness", all: "Alle Harnesses", values: options.harness, name: harnessName },
      { key: "model", label: "Modell", all: "Alle Modelle", values: modelOptions, name: modelName },
    ] as f (f.key)}
      {@const current = filters[f.key as keyof typeof filters]}
      <select class="filter num" aria-label={f.label} value={current ?? ""} onchange={(e) => setParam(f.key, e.currentTarget.value || null)} class:filter-on={!!current}>
        <option value="">{f.all}</option>
        {#if current && !f.values.includes(current)}<option value={current}>{f.name(current)}</option>{/if}
        {#each f.values as value (value)}<option {value}>{f.name(value)}</option>{/each}
      </select>
    {/each}
    <Segmented label="Mindest-Stichprobe" value={focus ? "focus" : "all"} onchange={(v) => setParam("n", v === "all" ? "alle" : null)}
      options={[{ value: "focus", label: "n>5" }, { value: "all", label: "alle" }]} />
    <span class="num flex items-center gap-1.5 pl-1 text-[11px]" class:text-ok={data?.source.kind === "sqlite"} class:text-warn={data?.source.kind === "fixture"}
      title={data?.source.kind === "fixture" ? `Demo-Fixtures · ${data.source.reason}` : "Lokaler Store, read-only"}>
      <Icon name={data?.source.kind === "fixture" ? "flask" : "database"} size={14} />{data?.source.kind === "fixture" ? "demo" : "lokal"}
    </span>
  </div>
</header>

<main id="main" class="relative mx-auto flex w-full max-w-[1680px] flex-1 flex-col gap-3 p-3 lg:p-4" aria-busy={loading}>
  {#if error}
    <p class="border border-crit bg-crit-soft p-3 text-crit">Insights konnten nicht geladen werden: {error}</p>
  {:else if !data}
    <div class="grid gap-3"><div class="h-72 animate-pulse bg-surface-1"></div><div class="h-56 animate-pulse bg-surface-1"></div></div>
  {:else}
    {#if loading}<div class="absolute top-0 right-0 left-0 h-px animate-pulse bg-select" aria-hidden="true"></div>{/if}
    <div class:opacity-60={loading} class="transition-opacity">
      {#if view === "v1"}
        <V1Review data={data.v1ReviewImpact} {focus} onopen={open} />
      {:else if view === "v2"}
        <V2Context data={data.v2ContextPareto} {harnesses} onopen={open} />
      {:else if view === "v3"}
        <V3Lanes data={data.v3WorktreeLanes} windowStartMs={data.windowStartMs} windowEndMs={data.windowEndMs} onopen={open} />
      {:else}
        <V4Explorer data={data.v4Explorer} {focus} onopen={open} onfilter={(key, value) => setParam(key, value)} />
      {/if}
    </div>
  {/if}
</main>

{#if drawer}
  {#key drawer.key}
    <ForensicsDrawer threadIds={drawer.ids} onclose={() => (drawer = null)} />
  {/key}
{/if}

<style>
  .tab {
    display: inline-flex;
    align-items: center;
    padding: 0 8px;
    border-bottom: 2px solid transparent;
    color: var(--text-2);
    font-size: 12px;
    font-weight: 500;
    white-space: nowrap;
    cursor: pointer;
  }
  .tab:hover {
    color: var(--text-1);
  }
  .tab[aria-current="page"] {
    border-bottom-color: var(--select);
    color: var(--text-1);
  }
  .tab:focus-visible {
    outline-offset: -2px;
  }
  .tab-quiet {
    margin-left: 6px;
    border-left: 1px solid var(--line);
    color: var(--text-3);
    font-size: 11.5px;
    font-weight: 400;
  }
  .filter {
    height: 26px;
    max-width: 136px;
    padding: 0 6px;
    border: 1px solid var(--line);
    background: var(--surface-0);
    color: var(--text-2);
    font-size: 11.5px;
  }
  .filter-on {
    border-color: var(--select);
    color: var(--text-1);
  }
</style>
