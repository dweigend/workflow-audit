<script lang="ts">
  import type { ForensicsData } from "#lib/insights-types.ts";
  import { alpha, base, valueAxis, type Theme } from "#lib/insights/chart-kit.ts";
  import { dateTime, harnessName, humanize, modelName, projectName, shortPath, threadTitle, tokens } from "#lib/insights/format.ts";
  import Icon from "../Icon.svelte";
  import Badge from "./Badge.svelte";
  import EChart from "./EChart.svelte";

  interface Props { threadIds: string[]; onclose: () => void }
  let { threadIds, onclose }: Props = $props();

  let index = $state(0);
  let override = $state<string | null>(null);
  let pickedEpisode = $state(0);
  let load = $state<{ id: string; status: "loading" | "ready" | "error"; data: ForensicsData | null; message?: string } | null>(null);
  let panel = $state<HTMLElement>();

  const current = $derived(override ?? threadIds[Math.min(index, threadIds.length - 1)] ?? null);

  $effect(() => {
    const id = current;
    if (!id) return;
    const controller = new AbortController();
    load = { id, status: "loading", data: null };
    pickedEpisode = 0;
    fetch(`/api/forensics/${encodeURIComponent(id)}`, { signal: controller.signal })
      .then(async (response) => {
        const body = await response.json();
        load = response.ok ? { id, status: "ready", data: body } : { id, status: "error", data: null, message: body.message ?? `HTTP ${response.status}` };
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted) load = { id, status: "error", data: null, message: String(error) };
      });
    return () => controller.abort();
  });

  $effect(() => {
    panel?.focus();
  });

  const data = $derived(load?.status === "ready" ? load.data : null);
  const episodes = $derived(data?.episodes.slice(0, 5) ?? []);
  const episode = $derived(episodes[pickedEpisode] ?? null);
  const slice = $derived(episode ? (episode.backwardSlice.filter((s) => s.inDependencySlice).length >= 5
    ? episode.backwardSlice.filter((s) => s.inDependencySlice) : episode.backwardSlice).slice(-15) : []);

  function step(delta: number) {
    override = null;
    index = (index + delta + threadIds.length) % threadIds.length;
  }

  function mini(theme: Theme) {
    const points = data?.context.points ?? [];
    return {
      ...base(theme, { top: 8, bottom: 4, left: 4, right: 8 }),
      tooltip: { ...base(theme).tooltip, trigger: "axis", formatter: (items: { value: [number, number] }[]) => `Call ${items[0]?.value[0]} · ${tokens(items[0]?.value[1])}` },
      xAxis: valueAxis(theme, { min: 1, max: "dataMax", axisLabel: { show: false }, splitLine: { show: false } }),
      yAxis: valueAxis(theme, { min: 0, max: Math.max(165_000, ...points.map((p) => p.contextTotalTokens)), splitNumber: 2, axisLabel: { color: theme.text3, fontSize: 10, formatter: (v: number) => tokens(v) } }),
      series: [{
        type: "line", symbol: "none", data: points.map((p) => [p.call, p.contextTotalTokens]),
        lineStyle: { color: theme.series[0], width: 1.25 }, areaStyle: { color: alpha(theme.series[0]!, 0.1) },
        markLine: { silent: true, symbol: "none", data: [{ yAxis: 150_000 }], lineStyle: { color: theme.crit, type: "solid", width: 1 }, label: { formatter: "150k", color: theme.crit, fontSize: 9.5, position: "insideEndTop" } },
      }],
    };
  }

  const relationLabel = { session: "Session", parent: "Parent", child: "Child" } as const;
</script>

<svelte:window onkeydown={(e) => { if (e.key === "Escape") onclose(); }} />

<div class="fixed inset-0 z-40 bg-black/40" role="presentation" onclick={onclose}></div>
<aside bind:this={panel} tabindex="-1" aria-label="Forensik" class="fixed top-0 right-0 bottom-0 z-50 flex w-full max-w-[560px] flex-col border-l border-line-strong bg-surface-0 outline-none">
  <header class="flex items-start gap-2 border-b border-line px-4 py-2.5">
    <div class="min-w-0 flex-1">
      <h2 class="truncate text-[13.5px] font-semibold text-text-1" title={data ? threadTitle(data.title, data.harness) : ""}>
        {data ? threadTitle(data.title, data.harness) : load?.status === "error" ? "Thread nicht gefunden" : "Lade Forensik …"}
      </h2>
      {#if data}
        <p class="num mt-0.5 truncate text-[11.5px] text-text-3">{projectName(data.projectName)} · {harnessName(data.harness)} · {modelName(data.model)}</p>
      {/if}
    </div>
    {#if threadIds.length > 1 && !override}
      <div class="num flex shrink-0 items-center gap-1 text-[11px] text-text-3">
        <button class="icon-btn !size-6" onclick={() => step(-1)} aria-label="Vorheriges Beispiel"><Icon name="chevronUp" size={14} class="-rotate-90" /></button>
        {Math.min(index, threadIds.length - 1) + 1}/{threadIds.length}
        <button class="icon-btn !size-6" onclick={() => step(1)} aria-label="Nächstes Beispiel"><Icon name="chevronDown" size={14} class="-rotate-90" /></button>
      </div>
    {/if}
    {#if override}<button class="ctl !h-6 shrink-0 border !border-line" onclick={() => (override = null)}>Zurück</button>{/if}
    <button class="icon-btn shrink-0" onclick={onclose} aria-label="Forensik schließen" title="Schließen (Esc)"><Icon name="close" size={15} /></button>
  </header>

  <div class="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto px-4 py-3 text-[12px]">
    {#if load?.status === "error"}
      <p class="text-text-3">{load.message}. Für diesen Thread liegen keine Trace-Spans im lokalen Store.</p>
    {:else if !data}
      <div class="h-40 animate-pulse bg-surface-1"></div>
    {:else}
      <section>
        <h3 class="mb-1 flex items-center justify-between text-[11.5px] font-semibold text-text-2">
          Kontext-Sägezahn <Badge n={data.context.points.length} level={null} title="n = Calls" />
        </h3>
        {#if data.context.points.length}
          <EChart label="Mini-Kontext-Sägezahn des Threads" height={110} build={mini} />
        {:else}
          <p class="text-text-3">Keine Kontext-Messung.</p>
        {/if}
      </section>

      <section>
        <h3 class="mb-1 flex items-center justify-between text-[11.5px] font-semibold text-text-2">Episoden <Badge n={data.episodes.length} level="E2" /></h3>
        {#if episodes.length}
          <ul class="flex flex-col border border-line">
            {#each episodes as e, i (i)}
              <li class="[&:not(:last-child)]:border-b [&:not(:last-child)]:border-line">
                <button class="grid w-full grid-cols-[minmax(0,1fr)_auto] gap-x-2 px-2 py-1.5 text-left hover:bg-surface-2" class:bg-select-soft={i === pickedEpisode} onclick={() => (pickedEpisode = i)} aria-pressed={i === pickedEpisode}>
                  <span class="truncate font-medium text-text-1">{humanize(e.mode)}</span>
                  <span class="num text-[10.5px] text-ok">{e.evidenceLevel}</span>
                  <span class="num truncate text-[11px] text-text-3" title={e.primaryFile ?? ""}>{e.primaryFile ? shortPath(e.primaryFile) : "—"} · {e.primaryTool ?? "—"}</span>
                  <span class="num text-[11px] text-text-3">{humanize(e.causeDomain)}</span>
                </button>
              </li>
            {/each}
          </ul>
        {:else}
          <p class="text-text-3">Keine Episoden erkannt.</p>
        {/if}
      </section>

      {#if episode}
        <section>
          <h3 class="mb-1 flex items-center justify-between text-[11.5px] font-semibold text-text-2">Backward-Slice <span class="num font-normal text-text-3">{slice.length} Schritte</span></h3>
          <ol class="flex flex-col">
            {#each slice as s, i (s.spanId)}
              <li class="num grid grid-cols-[3.2rem_4.5rem_minmax(0,1fr)] gap-x-2 border-l py-0.5 pl-2 text-[11px]" class:border-select={s.inDependencySlice} class:border-line={!s.inDependencySlice} class:text-text-3={!s.inDependencySlice}>
                <span class="text-text-3">{i === slice.length - 1 ? "Effekt" : `−${slice.length - 1 - i}`}</span>
                <span class="truncate text-text-2">{humanize(s.kind)}</span>
                <span class="truncate text-text-1" title={s.files.join("\n")}>{s.tool ?? ""}{s.files.length ? ` ${shortPath(s.files[0]!)}` : ""}{s.moreCount ? ` +${s.moreCount}` : ""}</span>
              </li>
            {/each}
          </ol>
        </section>
      {/if}

      <section>
        <h3 class="mb-1 text-[11.5px] font-semibold text-text-2">Top-5 Carry-Cost-Spans</h3>
        {#if data.topCarryCostSpans.length}
          <table class="num w-full text-[11px]">
            <thead class="text-text-3"><tr><th class="text-left font-normal">Tool</th><th class="text-left font-normal">Zeit</th><th class="text-right font-normal">Result</th><th class="text-right font-normal">× Turns</th><th class="text-right font-normal">Carry</th></tr></thead>
            <tbody>
              {#each data.topCarryCostSpans.slice(0, 5) as c (c.spanId)}
                <tr class="border-t border-line"><td class="py-0.5 text-text-1">{c.tool ?? "—"}</td><td class="text-text-3">{dateTime(c.atMs)}</td><td class="text-right">{tokens(c.resultTokensEst)}</td><td class="text-right text-text-3">{c.remainingLlmTurns}</td><td class="text-right font-semibold text-warn">{tokens(c.carryCostTokens)}</td></tr>
              {/each}
            </tbody>
          </table>
        {:else}
          <p class="text-text-3">Keine Carry-Cost gemessen.</p>
        {/if}
      </section>

      {#if data.linkedThreads.length}
        <section>
          <h3 class="mb-1 text-[11.5px] font-semibold text-text-2">Verknüpfte Threads</h3>
          <ul class="flex flex-col">
            {#each data.linkedThreads.filter((l) => l.threadId !== data.threadId).slice(0, 6) as l (l.threadId)}
              <li>
                <button class="grid w-full grid-cols-[3.6rem_minmax(0,1fr)] gap-x-2 px-1 py-0.5 text-left text-[11.5px] hover:bg-surface-2" onclick={() => (override = l.threadId)}>
                  <span class="num text-text-3">{relationLabel[l.relation]}</span>
                  <span class="truncate text-text-1">{threadTitle(l.title, l.harness)} <span class="text-text-3">· {modelName(l.model)}</span></span>
                </button>
              </li>
            {/each}
          </ul>
        </section>
      {/if}

      <a class="ctl self-start border !border-line" href={`/threads/${encodeURIComponent(data.threadId)}`}>Graph öffnen</a>
    {/if}
  </div>
</aside>
