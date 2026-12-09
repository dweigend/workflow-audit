<script lang="ts">
  import type { GitLane, InsightsData, Rate, WorktreeClass, WorktreeLane } from "#lib/insights-types.ts";
  import { alpha, axisName, base, categoryAxis, esc, valueAxis, type CustomApi, type Theme } from "#lib/insights/chart-kit.ts";
  import { dateTime, harnessName, pct, pctRange, projectName, signed, threadTitle, worktreeClassNames } from "#lib/insights/format.ts";
  import { wilsonCI } from "#lib/stats.ts";
  import Badge from "./Badge.svelte";
  import EChart from "#lib/components/EChart.svelte";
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
  function laneChart<T>(
    theme: Theme, rows: T[], describe: (row: T) => { label: string; start: number | null; end: number },
    tooltip: (row: T, label: string) => string, axisLabel: string, labelWidth: number,
    draw: (row: T, at: (time: number) => number, center: number, x: number, width: number) => object,
  ) {
    const lanes = rows.map(describe);
    const min = extent(lanes.map((lane) => lane.start));
    const formatDate = (time: number) => windowEndMs - min < 3 * 86_400_000
      ? dateTime(time) : new Date(time).toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" });
    return {
      ...base(theme, { bottom: 28, right: 92 }, ({ dataIndex }: { dataIndex: number }) => tooltip(rows[dataIndex]!, lanes[dataIndex]!.label)),
      yAxis: categoryAxis(theme, lanes.map((lane) => lane.label), { axisLabel: { color: theme.text2, fontSize: 11, width: labelWidth, overflow: "truncate" } }),
      xAxis: {
        ...valueAxis(theme, { type: "time", min, max: windowEndMs, axisLabel: { color: theme.text3, fontSize: 10.5, hideOverlap: true, formatter: formatDate } }),
        splitLine: { show: true, lineStyle: { color: theme.line } }, ...axisName(theme, axisLabel),
      },
      series: [{
        type: "custom", encode: { x: [1, 2], y: 0 },
        data: lanes.map(({ start, end }, i) => [i, start ?? windowEndMs, end]),
        renderItem: ({ dataIndex }: { dataIndex: number }, api: CustomApi) => {
          const { start, end } = lanes[dataIndex]!;
          const point = (time: number) => api.coord([Math.min(windowEndMs, Math.max(min, time)), dataIndex]);
          const [x, center] = point(start ?? windowEndMs);
          return draw(rows[dataIndex]!, (time) => point(time)[0]!, center!, x!, Math.max(2, point(end)[0]! - x!));
        },
      }],
    };
  }

  const rect = (x: number, center: number, width: number, height: number, fill: string, stroke?: string) =>
    ({ type: "rect", shape: { x, y: center - height / 2, width, height }, style: { fill, stroke, lineWidth: 1 } });
  const polygon = (points: number[][], fill: string) => ({ type: "polygon", shape: { points }, style: { fill } });

  function gitChart(theme: Theme) {
    return laneChart(theme, gitRows, (g) => ({
      label: `${projectName(g.projectName)} · ${g.branch ?? "Merge ohne Branch-Ref"} · ${g.commitCount}c ${signed(g.netLoc)}`,
      start: laneStart(g), end: g.worktreeRemovedAtMs ?? g.branchDeletedAtMs ?? g.mergedAtMs ?? windowEndMs,
    }), (g, label) => `<b>${esc(label)}</b><br/>Fork ${esc(dateTime(g.createdAtMs))} · Merge ${esc(dateTime(g.mergedAtMs))}<br/>Branch-Delete ${esc(dateTime(g.branchDeletedAtMs))} · Worktree-Remove ${esc(dateTime(g.worktreeRemovedAtMs))}<br/>${esc(g.commitCount)} Commits · Netto ${esc(signed(g.netLoc))} LOC · ${branchOpen(g) ? "STILL OPEN" : esc(g.status.replace("_", " "))}`,
    "Fork → Merge → Delete → WT-Remove", 380, (g, at, y, x, width) => {
      const open = branchOpen(g);
      const color = open ? theme.crit : theme.series[0]!;
      const marks = [rect(x, y, width, 6, alpha(color, open ? 0.35 : 0.5))] as object[];
      const add = (time: number | null, draw: (x: number) => object) => {
        if (time != null) marks.push(draw(at(time)));
      };
      add(g.createdAtMs, (x) => polygon([[x, y - 6], [x + 6, y], [x, y + 6], [x - 6, y]], theme.text1));
      add(g.mergedAtMs, (cx) => ({ type: "circle", shape: { cx, cy: y, r: 5 }, style: { fill: theme.ok, stroke: theme.surface0, lineWidth: 1 } }));
      add(g.branchDeletedAtMs, (x) => ({ type: "path", shape: { pathData: `M${x - 4} ${y - 4}L${x + 4} ${y + 4}M${x + 4} ${y - 4}L${x - 4} ${y + 4}` }, style: { stroke: theme.text2, lineWidth: 1.5 } }));
      add(g.worktreeRemovedAtMs, (x) => rect(x - 4, y, 8, 8, theme.text3));
      if (open) {
        const end = at(g.worktreeRemovedAtMs ?? g.branchDeletedAtMs ?? g.mergedAtMs ?? windowEndMs) + 2;
        marks.push(polygon([[end, y - 5], [end + 7, y], [end, y + 5]], color),
          { type: "text", style: { x: end + 10, y, text: "STILL OPEN", fill: color, font: "600 9.5px 'JetBrains Mono', monospace", verticalAlign: "middle" } });
      }
      return { type: "group", children: marks };
    });
  }

  function worktreeChart(theme: Theme) {
    return laneChart(theme, visible, (w) => ({
      label: `${threadTitle(w.title, w.harness)} · ${projectName(w.projectName)}`, start: w.startedAtMs, end: laneEnd(w),
    }), (w) => `<b>${esc(threadTitle(w.title, w.harness))}</b><br/>${esc(projectName(w.projectName))} · ${esc(harnessName(w.harness))}${w.branch ? ` · ${esc(w.branch)}` : ""}<br/>${esc(worktreeClassNames[w.classification])} · ${esc(w.writes)} Writes${w.worktreeWrites == null ? "" : ` · Worktree gesamt ${esc(w.worktreeWrites)}`}<br/>${esc(dateTime(w.startedAtMs))} → ${esc(dateTime(laneEnd(w)))} (${w.endedAtMs != null ? "archiviert" : "letzte Aktivität"})`,
    "Start → archiviert / zuletzt aktiv", 300, (w, _at, y, x, width) => {
      const color = classColor(theme, w.classification);
      return rect(x, y, width, 10, alpha(color, w.classification === "read_only_worktree" ? 0.35 : 0.7), color);
    });
  }
  const pick = (rows: { threadId: string | null }[]) => ({ dataIndex }: { dataIndex: number }) => {
    const id = rows[dataIndex]?.threadId;
    if (id) onopen([id]);
  };
  const toneClass = { ok: "text-ok", warn: "text-warn", crit: "text-crit", neutral: "text-text-1" } as const;
</script>

{#snippet kpi(label: string, rate: Rate, tone: keyof typeof toneClass, title: string)}
  <div class="flex min-w-0 flex-col gap-0.5 border-line px-3 py-2 [&:not(:last-child)]:border-r" {title}>
    <dt class="truncate text-[11px] text-text-3">{label}</dt>
    <dd class="num flex flex-wrap items-baseline gap-x-2">
      <span class={["text-[20px] font-semibold tracking-tight", toneClass[tone]]}>{pct(rate.rate)}</span>
      <span class="text-[11px] text-text-2">95% {pctRange(rate.ciLow, rate.ciHigh)}</span>
      <span class="text-[11px] text-text-3">{rate.k}/{rate.n}</span>
    </dd>
  </div>
{/snippet}
<div class="flex flex-col gap-3">
  <dl class="grid grid-cols-2 border border-line bg-surface-1 sm:grid-cols-3 xl:grid-cols-5">
    {@render kpi("Parallel-Write gerechtfertigt", data.concurrentWriteRate, "ok", "Threads im Worktree mit gleichzeitig schreibendem Thread im selben Repo (n = Threads)")}
    {@render kpi("Single-Writer-Overhead", singleWriter, "warn", "Threads im Worktree mit Writes, aber ohne parallelen Writer (n = Threads)")}
    {@render kpi("Read-only-Threads im Worktree", data.readOnlyRate, "neutral", "Threads im Worktree ohne eigenen Write (n = Threads; Geschwister-Threads können schreiben)")}
    {@render kpi("Read-only-Worktrees", data.readOnlyWorktreeRate, "neutral", "Distinkte Worktrees (Workspace, Branch), in denen kein einziger Thread schrieb (n = Worktrees)")}
    {@render kpi("Branch noch offen", openGit, "crit", "Git-Feature-Branches mit Status STILL OPEN (ohne main/master)")}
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
      <EChart label="Git-Branch-Lanes je Repo" height={Math.max(120, gitRows.length * 28 + 50)} build={gitChart} onpick={pick(gitRows)} />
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
      <EChart label="Threads im Worktree nach Klassifikation" height={visible.length * 20 + 50} build={worktreeChart} onpick={pick(visible)} />
      {#if shown.length > limit}
        <button class="ctl mx-auto mt-1 border !border-line" onclick={() => (limit += 40)}>40 weitere Threads</button>
      {/if}
    {:else}
      <p class="p-6 text-text-3">Keine Threads im Worktree in diesem Filter.</p>
    {/if}
  </Panel>
</div>
