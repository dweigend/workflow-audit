<script lang="ts">
  import type { GitLane, InsightsData, Rate, WorktreeClass, WorktreeLane } from "#lib/insights-types.ts";
  import { alpha, axisName, base, categoryAxis, esc, valueAxis, type CustomApi, type Theme } from "#lib/insights/chart-kit.ts";
  import { dateTime, harnessName, pct, pctRange, projectName, signed, threadTitle, worktreeClassNames } from "#lib/insights/format.ts";
  import { wilsonCI } from "#lib/stats.ts";
  import Badge from "./Badge.svelte";
  import EChart from "./EChart.svelte";
  import Hint from "./Hint.svelte";
  import Panel from "./Panel.svelte";
  import Segmented from "./Segmented.svelte";

  interface Props { data: InsightsData["v3WorktreeLanes"]; windowStartMs: number | null; windowEndMs: number; onopen: (threadIds: string[]) => void }
  let { data, windowStartMs, windowEndMs, onopen }: Props = $props();

  const classes: WorktreeClass[] = ["justified_concurrent_write", "single_writer_overhead", "read_only_worktree"];
  const classColor = (theme: Theme, c: WorktreeClass) =>
    c === "justified_concurrent_write" ? theme.ok : c === "single_writer_overhead" ? theme.warn : theme.text3;

  const classCss: Record<WorktreeClass, string> = {
    justified_concurrent_write: "var(--status-ok)", single_writer_overhead: "var(--status-warn)", read_only_worktree: "var(--text-3)",
  };
  const isDefaultBranch = (g: GitLane) => g.branch === "main" || g.branch === "master";
  const branchOpen = (g: GitLane) => g.status === "still_open" && !isDefaultBranch(g);
  const laneEnd = (w: WorktreeLane) => w.endedAtMs ?? w.lastActivityMs;
  const worktrees = $derived(data.worktreeLanes);
  const singleWriter = $derived(wilsonCI(worktrees.filter((w) => w.classification === "single_writer_overhead").length, worktrees.length));
  const topicLanes = $derived(data.gitLanes.filter((g) => !isDefaultBranch(g)));
  const openGit = $derived(wilsonCI(topicLanes.filter(branchOpen).length, topicLanes.length));
  const kpis = $derived<{ label: string; rate: Rate; tone: "ok" | "warn" | "crit" | "neutral"; title: string }[]>([
    { label: "Parallel-Write gerechtfertigt", rate: data.concurrentWriteRate, tone: "ok", title: "Threads im Worktree mit gleichzeitig schreibendem Thread im selben Repo (n = Threads)" },
    { label: "Single-Writer-Overhead", rate: singleWriter, tone: "warn", title: "Threads im Worktree mit Writes, aber ohne parallelen Writer (n = Threads)" },
    { label: "Read-only-Threads im Worktree", rate: data.readOnlyRate, tone: "neutral", title: "Threads im Worktree ohne eigenen Write (n = Threads; Geschwister-Threads können schreiben)" },
    { label: "Read-only-Worktrees", rate: data.readOnlyWorktreeRate, tone: "neutral", title: "Distinkte Worktrees (Workspace, Branch), in denen kein einziger Thread schrieb (n = Worktrees)" },
    { label: "Branch noch offen", rate: openGit, tone: "crit", title: "Git-Feature-Branches mit Status STILL OPEN (ohne main/master)" },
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
        return `<b>${esc(label(g))}</b><br/>Fork ${esc(dateTime(g.createdAtMs))} · Merge ${esc(dateTime(g.mergedAtMs))}<br/>Branch-Delete ${esc(dateTime(g.branchDeletedAtMs))} · Worktree-Remove ${esc(dateTime(g.worktreeRemovedAtMs))}<br/>${esc(g.commitCount)} Commits · Netto ${esc(signed(g.netLoc))} LOC · ${branchOpen(g) ? "STILL OPEN" : esc(g.status.replace("_", " "))}`;
      } },
      yAxis: categoryAxis(theme, rows.map(label), { axisLabel: { color: theme.text2, fontSize: 11, width: 380, overflow: "truncate" } }),
      xAxis: { ...timeAxis(theme, axisMin), ...axisName(theme, "Fork → Merge → Delete → WT-Remove") },
      series: [{
        type: "custom", data: rows.map((g, i) => [i, laneStart(g) ?? windowEndMs, g.worktreeRemovedAtMs ?? g.branchDeletedAtMs ?? g.mergedAtMs ?? windowEndMs]),
        encode: { x: [1, 2], y: 0 },
        renderItem: (params: { dataIndex: number }, api: CustomApi) => {
          const g = rows[params.dataIndex]!;
          const open = branchOpen(g);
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
        return `<b>${esc(threadTitle(w.title, w.harness))}</b><br/>${esc(projectName(w.projectName))} · ${esc(harnessName(w.harness))}${w.branch ? ` · ${esc(w.branch)}` : ""}<br/>${esc(worktreeClassNames[w.classification])} · ${esc(w.writes)} Writes${w.worktreeWrites == null ? "" : ` · Worktree gesamt ${esc(w.worktreeWrites)}`}<br/>${esc(dateTime(w.startedAtMs))} → ${esc(dateTime(laneEnd(w)))} (${w.endedAtMs != null ? "archiviert" : "letzte Aktivität"})`;
      } },
      yAxis: categoryAxis(theme, rows.map(label), { axisLabel: { color: theme.text2, fontSize: 11, width: 300, overflow: "truncate" } }),
      xAxis: { ...timeAxis(theme, axisMin), ...axisName(theme, "Start → archiviert / zuletzt aktiv") },
      series: [{
        type: "custom", data: rows.map((w, i) => [i, w.startedAtMs, laneEnd(w)]),
        encode: { x: [1, 2], y: 0 },
        renderItem: (params: { dataIndex: number }, api: CustomApi) => {
          const w = rows[params.dataIndex]!;
          const color = classColor(theme, w.classification);
          const { a, y, width } = bar(api, axisMin, params.dataIndex, w.startedAtMs, laneEnd(w), 10);
          return { type: "rect", shape: { x: a[0], y, width, height: 10 }, style: { fill: alpha(color, w.classification === "read_only_worktree" ? 0.35 : 0.7), stroke: color, lineWidth: 1 } };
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
    info={["Rote Lane ohne Ende = rechts-zensiert (STILL OPEN)", "main/master zählt nicht als offen"]}>
    {#snippet meta()}
      <span class="num inline-flex items-center gap-3 text-[10.5px] text-text-2" aria-label="Legende">
        <span class="inline-flex items-center gap-1"><svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M5 0L10 5L5 10L0 5Z" fill="var(--text-1)" /></svg>Fork</span>
        <span class="inline-flex items-center gap-1"><svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><circle cx="5" cy="5" r="4.5" fill="var(--status-ok)" /></svg>Merge</span>
        <span class="inline-flex items-center gap-1"><svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M1 1L9 9M9 1L1 9" stroke="var(--text-2)" stroke-width="1.5" /></svg>Delete</span>
        <span class="inline-flex items-center gap-1"><svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><rect x="1" y="1" width="8" height="8" fill="var(--text-3)" /></svg>WT weg</span>
        <span class="inline-flex items-center gap-1"><svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M1 0L9 5L1 10Z" fill="var(--status-crit)" /></svg>offen</span>
      </span>
      <Hint text="Klick → Thread" />
      <Badge n={gitRows.length} level="E1" />
    {/snippet}
    {#if gitRows.length}
      <EChart label="Git-Branch-Lanes je Repo" height={Math.max(120, gitRows.length * 28 + 50)} build={gitChart} onpick={(p) => { const id = gitRows[p.dataIndex]?.threadId; if (id) onopen([id]); }} />
    {:else}
      <p class="p-6 text-text-3">Keine Git-Lanes in diesem Filter.</p>
    {/if}
  </Panel>

  <Panel title="Lohnt sich der Worktree — oder schreibt nur ein Thread?"
    info={["n = Threads im Worktree, nicht distinkte Worktrees", `Neueste ${visible.length} von ${shown.length}`]}>
    {#snippet meta()}
      <Segmented label="Klasse" value={classFilter} onchange={(v) => { classFilter = v; limit = 40; }}
        options={[{ value: "all", label: "Alle" }, ...classes.map((c) => ({ value: c, label: worktreeClassNames[c], color: classCss[c] }))]} />
      <Hint text="Klick → Forensik" />
      <Badge n={shown.length} level="E1" />
    {/snippet}
    {#if visible.length}
      <EChart label="Threads im Worktree nach Klassifikation" height={visible.length * 20 + 50} build={worktreeChart} onpick={(p) => { const id = visible[p.dataIndex]?.threadId; if (id) onopen([id]); }} />
      {#if shown.length > limit}
        <button class="ctl mx-auto mt-1 border !border-line" onclick={() => (limit += 40)}>40 weitere Threads</button>
      {/if}
    {:else}
      <p class="p-6 text-text-3">Keine Threads im Worktree in diesem Filter.</p>
    {/if}
  </Panel>
</div>
