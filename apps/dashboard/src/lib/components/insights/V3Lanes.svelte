<script lang="ts">
  import type { GitLane, InsightsData, Rate, WorktreeClass, WorktreeLane } from "#lib/insights-types.ts";
  import { alpha, axisName, base, categoryAxis, valueAxis, type CustomApi, type Theme } from "#lib/insights/chart-kit.ts";
  import { dateTime, harnessName, pct, pctRange, projectName, signed, threadTitle, worktreeClassNames } from "#lib/insights/format.ts";
  import { wilsonCI } from "#lib/stats.ts";
  import Badge from "./Badge.svelte";
  import EChart from "./EChart.svelte";
  import Panel from "./Panel.svelte";
  import Segmented from "./Segmented.svelte";

  interface Props { data: InsightsData["v3WorktreeLanes"]; windowStartMs: number | null; windowEndMs: number; onopen: (threadIds: string[]) => void }
  let { data, windowStartMs, windowEndMs, onopen }: Props = $props();

  const classes: WorktreeClass[] = ["justified_concurrent_write", "single_writer_overhead", "read_only_worktree"];
  const classColor = (theme: Theme, c: WorktreeClass) =>
    c === "justified_concurrent_write" ? theme.ok : c === "single_writer_overhead" ? theme.warn : theme.text3;

  const worktrees = $derived(data.worktreeLanes);
  const singleWriter = $derived(wilsonCI(worktrees.filter((w) => w.classification === "single_writer_overhead").length, worktrees.length));
  const openGit = $derived(wilsonCI(data.gitLanes.filter((g) => g.status === "still_open").length, data.gitLanes.length));
  const kpis = $derived<{ label: string; rate: Rate; tone: "ok" | "warn" | "crit" | "neutral"; title: string }[]>([
    { label: "Parallel-Write gerechtfertigt", rate: data.concurrentWriteRate, tone: "ok", title: "Worktree mit gleichzeitig schreibendem Thread im selben Repo" },
    { label: "Single-Writer-Overhead", rate: singleWriter, tone: "warn", title: "Worktree mit Writes, aber ohne parallelen Writer" },
    { label: "Read-only-Worktree", rate: data.readOnlyRate, tone: "neutral", title: "Worktree ohne einen einzigen Write" },
    { label: "Worktree noch offen", rate: data.stillOpenRate, tone: "crit", title: "Rechts-zensiert: kein Ende im Beobachtungsfenster" },
    { label: "Branch noch offen", rate: openGit, tone: "crit", title: "Git-Lanes mit Status STILL OPEN" },
  ]);

  let classFilter = $state<WorktreeClass | "all">("all");
  let limit = $state(40);
  const shown = $derived(worktrees.filter((w) => classFilter === "all" || w.classification === classFilter)
    .toSorted((a, b) => b.startedAtMs - a.startedAtMs));
  const visible = $derived(shown.slice(0, limit));

  const gitRows = $derived(data.gitLanes.toSorted((a, b) => (a.projectName ?? a.repoKey).localeCompare(b.projectName ?? b.repoKey)
    || (laneStart(b) ?? 0) - (laneStart(a) ?? 0)));
  function laneStart(g: GitLane) {
    return g.createdAtMs ?? [g.mergedAtMs, g.branchDeletedAtMs, g.worktreeRemovedAtMs].filter((v): v is number => v != null).sort((a, b) => a - b)[0] ?? null;
  }

  /** Each lane chart spans its own observed extent so recent lanes are not squeezed against the right edge. */
  function extent(starts: (number | null)[]) {
    const known = starts.filter((t): t is number => t != null && t < windowEndMs);
    const first = known.length ? Math.min(...known) : windowEndMs - 86_400_000;
    const floor = Math.max(windowStartMs ?? first, first);
    return floor - Math.max(3_600_000, (windowEndMs - floor) * 0.03);
  }
  const timeAxis = (theme: Theme, min: number) => ({
    ...valueAxis(theme, { type: "time", min, max: windowEndMs, axisLabel: { color: theme.text3, fontSize: 10.5, hideOverlap: true, formatter: (v: number) => (windowEndMs - min < 3 * 86_400_000 ? new Date(v).toLocaleString("de-DE", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : new Date(v).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" })) } }),
    splitLine: { show: true, lineStyle: { color: theme.line } },
  });

  const clampT = (t: number, min: number) => Math.min(windowEndMs, Math.max(min, t));

  function bar(api: CustomApi, min: number, row: number, start: number, end: number, thickness: number) {
    const a = api.coord([clampT(start, min), row]);
    const b = api.coord([clampT(end, min), row]);
    return { a, b, y: a[1]! - thickness / 2, width: Math.max(2, b[0]! - a[0]!) };
  }

  function censor(x: number, y: number, color: string) {
    return [
      { type: "polygon", shape: { points: [[x, y - 5], [x + 7, y], [x, y + 5]] }, style: { fill: color } },
      { type: "text", style: { x: x + 10, y, text: "STILL OPEN", fill: color, font: "600 9.5px 'JetBrains Mono', monospace", verticalAlign: "middle" } },
    ];
  }

  function gitChart(theme: Theme) {
    const rows = gitRows;
    const axisMin = extent(rows.map(laneStart));
    const label = (g: GitLane) => `${projectName(g.projectName)} · ${g.branch ?? "Merge ohne Branch-Ref"} · ${g.commitCount}c ${signed(g.netLoc)}`;
    return {
      ...base(theme, { bottom: 28, right: 92 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number }) => {
        const g = rows[p.dataIndex]!;
        return `<b>${label(g)}</b><br/>Fork ${dateTime(g.createdAtMs)} · Merge ${dateTime(g.mergedAtMs)}<br/>Branch-Delete ${dateTime(g.branchDeletedAtMs)} · Worktree-Remove ${dateTime(g.worktreeRemovedAtMs)}<br/>${g.commitCount} Commits · Netto ${signed(g.netLoc)} LOC · ${g.status === "still_open" ? "STILL OPEN" : g.status.replace("_", " ")}`;
      } },
      yAxis: categoryAxis(theme, rows.map(label), { axisLabel: { color: theme.text2, fontSize: 11, width: 380, overflow: "truncate" } }),
      xAxis: { ...timeAxis(theme, axisMin), ...axisName(theme, "Fork → Commits → Merge → Branch-Delete → Worktree-Remove") },
      series: [{
        type: "custom", data: rows.map((g, i) => [i, laneStart(g) ?? windowEndMs, g.worktreeRemovedAtMs ?? g.branchDeletedAtMs ?? g.mergedAtMs ?? windowEndMs]),
        encode: { x: [1, 2], y: 0 },
        renderItem: (params: { dataIndex: number }, api: CustomApi) => {
          const g = rows[params.dataIndex]!;
          const open = g.status === "still_open";
          const color = open ? theme.crit : theme.series[0]!;
          const start = laneStart(g) ?? windowEndMs;
          const end = g.worktreeRemovedAtMs ?? g.branchDeletedAtMs ?? g.mergedAtMs ?? windowEndMs;
          const { a, b, y, width } = bar(api, axisMin, params.dataIndex, start, end, 6);
          const cy = a[1]!;
          const at = (t: number | null) => (t == null ? null : api.coord([clampT(t, axisMin), params.dataIndex])[0]!);
          const marks = [] as unknown[];
          const fork = at(g.createdAtMs);
          if (fork != null) marks.push({ type: "polygon", shape: { points: [[fork, cy - 6], [fork + 6, cy], [fork, cy + 6], [fork - 6, cy]] }, style: { fill: theme.text1 } });
          const merge = at(g.mergedAtMs);
          if (merge != null) marks.push({ type: "circle", shape: { cx: merge, cy, r: 5 }, style: { fill: theme.ok, stroke: theme.surface0, lineWidth: 1 } });
          const del = at(g.branchDeletedAtMs);
          if (del != null) marks.push({ type: "path", shape: { pathData: `M${del - 4} ${cy - 4}L${del + 4} ${cy + 4}M${del + 4} ${cy - 4}L${del - 4} ${cy + 4}` }, style: { stroke: theme.text2, lineWidth: 1.5 } });
          const rm = at(g.worktreeRemovedAtMs);
          if (rm != null) marks.push({ type: "rect", shape: { x: rm - 4, y: cy - 4, width: 8, height: 8 }, style: { fill: theme.text3 } });
          return {
            type: "group",
            children: [
              { type: "rect", shape: { x: a[0], y, width, height: 6 }, style: { fill: alpha(color, open ? 0.35 : 0.5) } },
              ...marks,
              ...(open ? censor(b[0]! + 2, cy, theme.crit) : []),
            ],
          };
        },
      }],
    };
  }

  function worktreeChart(theme: Theme) {
    const rows = visible;
    const axisMin = extent(rows.map((w) => w.startedAtMs));
    const label = (w: WorktreeLane) => `${threadTitle(w.title, w.harness)} · ${projectName(w.projectName)}`;
    return {
      ...base(theme, { bottom: 28, right: 92 }),
      tooltip: { ...base(theme).tooltip, trigger: "item", formatter: (p: { dataIndex: number }) => {
        const w = rows[p.dataIndex]!;
        return `<b>${threadTitle(w.title, w.harness)}</b><br/>${projectName(w.projectName)} · ${harnessName(w.harness)}${w.branch ? ` · ${w.branch}` : ""}<br/>${worktreeClassNames[w.classification]} · ${w.writes} Writes<br/>${dateTime(w.startedAtMs)} → ${w.stillOpen ? "STILL OPEN" : dateTime(w.endedAtMs)}`;
      } },
      yAxis: categoryAxis(theme, rows.map(label), { axisLabel: { color: theme.text2, fontSize: 11, width: 300, overflow: "truncate" } }),
      xAxis: { ...timeAxis(theme, axisMin), ...axisName(theme, "T3-Worktree aktiv  (Start → Ende, ▶ = rechts-zensiert)") },
      series: [{
        type: "custom", data: rows.map((w, i) => [i, w.startedAtMs, w.endedAtMs ?? windowEndMs]),
        encode: { x: [1, 2], y: 0 },
        renderItem: (params: { dataIndex: number }, api: CustomApi) => {
          const w = rows[params.dataIndex]!;
          const color = classColor(theme, w.classification);
          const { a, b, y, width } = bar(api, axisMin, params.dataIndex, w.startedAtMs, w.endedAtMs ?? windowEndMs, 10);
          return {
            type: "group",
            children: [
              { type: "rect", shape: { x: a[0], y, width, height: 10 }, style: { fill: alpha(color, w.classification === "read_only_worktree" ? 0.35 : 0.7), stroke: color, lineWidth: 1 } },
              ...(w.stillOpen ? censor(b[0]! + 2, a[1]!, theme.crit) : []),
            ],
          };
        },
      }],
    };
  }

  const toneClass = { ok: "text-ok", warn: "text-warn", crit: "text-crit", neutral: "text-text-1" } as const;
</script>

<div class="flex flex-col gap-3">
  <dl class="grid grid-cols-2 border border-line bg-surface-1 sm:grid-cols-3 xl:grid-cols-5">
    {#each kpis as k (k.label)}
      <div class="flex min-w-0 flex-col gap-0.5 border-line px-3 py-2 [&:not(:last-child)]:border-r" title={k.title}>
        <dt class="truncate text-[11px] text-text-3">{k.label}</dt>
        <dd class="num flex flex-wrap items-baseline gap-x-2">
          <span class={`text-[20px] font-semibold tracking-tight ${toneClass[k.tone]}`}>{pct(k.rate.rate)}</span>
          <span class="text-[11px] text-text-2">95% {pctRange(k.rate.ciLow, k.rate.ciHigh)}</span>
          <span class="text-[11px] text-text-3">{k.rate.k}/{k.rate.n}</span>
        </dd>
      </div>
    {/each}
  </dl>

  <Panel title="Welche Branches wurden sauber gemergt und aufgeräumt?"
    note="◆ Fork · ● Merge · ✕ Branch-Delete · ■ Worktree-Remove. Rote Lanes ohne Ende sind rechts-zensiert (STILL OPEN im Fenster). Klick öffnet den verknüpften Thread.">
    {#snippet meta()}<Badge n={gitRows.length} level="E1" />{/snippet}
    {#if gitRows.length}
      <EChart label="Git-Branch-Lanes je Repo" height={Math.max(120, gitRows.length * 28 + 50)} build={gitChart} onpick={(p) => { const id = gitRows[p.dataIndex]?.threadId; if (id) onopen([id]); }} />
    {:else}
      <p class="p-6 text-text-3">Keine Git-Lanes in diesem Filter.</p>
    {/if}
  </Panel>

  <Panel title="Lohnt sich der Worktree — oder schreibt nur ein Thread?"
    note={`Neueste ${visible.length} von ${shown.length} Worktree-Lanes. Grün = gerechtfertigter Parallel-Write, Gelb = Single-Writer-Overhead, Grau = Read-only. Klick öffnet die Forensik.`}>
    {#snippet meta()}
      <Segmented label="Klasse" value={classFilter} onchange={(v) => { classFilter = v; limit = 40; }}
        options={[{ value: "all", label: "Alle" }, ...classes.map((c) => ({ value: c, label: worktreeClassNames[c] }))]} />
      <Badge n={shown.length} level="E1" />
    {/snippet}
    {#if visible.length}
      <EChart label="T3-Worktree-Lanes nach Klassifikation" height={visible.length * 20 + 50} build={worktreeChart} onpick={(p) => { const id = visible[p.dataIndex]?.threadId; if (id) onopen([id]); }} />
      {#if shown.length > limit}
        <button class="ctl mx-auto mt-1 border !border-line" onclick={() => (limit += 40)}>40 weitere Lanes</button>
      {/if}
    {:else}
      <p class="p-6 text-text-3">Keine Worktree-Lanes in diesem Filter.</p>
    {/if}
  </Panel>
</div>
