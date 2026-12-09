import { goto } from "$app/navigation";
import { page } from "$app/state";
import { insightWindows, type InsightsData, type InsightWindow } from "#lib/insights-types.ts";
import { harnessName, modelName, unknownModel } from "#lib/insights/format.ts";

const viewIds = ["v1", "v2", "v3", "v4"] as const;
type ViewId = typeof viewIds[number];
type FilterKey = "project" | "harness" | "model";

export class Dashboard {
  private known = { project: new Set<string>(), harness: new Set<string>(), model: new Map<string, number>() };
  private options = $state.raw({ project: [] as string[], harness: [] as string[], model: [] as string[] });
  private result = $state.raw<{ query: string; data: InsightsData }>();
  private params = $derived(page.url.searchParams);
  private query = $derived.by(() => {
    const query = new URLSearchParams({ window: this.window });
    for (const key of ["project", "harness", "model"]) {
      const value = this.params.get(key);
      if (value) query.set(key, value);
    }
    return query.toString();
  });

  id = $derived(viewIds.find((id) => id === this.params.get("view")) ?? "v1");
  window = $derived(insightWindows.find((w) => w === this.params.get("window")) ?? "30d");
  focus = $derived(this.params.get("n") !== "alle");
  sample = $derived(this.focus ? "focus" : "all");
  error = $state<string>();
  drawer = $state.raw<{ ids: string[]; key: number }>();
  data = $derived(this.result?.data);
  loading = $derived(!this.error && this.result?.query !== this.query);
  fixture = $derived(this.data?.source.kind === "fixture" ? this.data.source : undefined);
  live = $derived(this.data?.source.kind === "sqlite");
  harnesses = $derived([...new Set(this.data?.v4Explorer.records.map((r) => r.harness))].sort());
  project = $derived(this.filter("project", String));
  harness = $derived(this.filter("harness", harnessName));
  model = $derived(this.filter("model", modelName));

  constructor() {
    $effect(() => {
      const controller = new AbortController();
      this.error = undefined;
      void this.load(this.query, controller.signal);
      return () => controller.abort();
    });
  }

  private async load(query: string, signal: AbortSignal) {
    try {
      const response = await fetch(`/api/insights?${query}`, { signal });
      const body = await response.json();
      if (signal.aborted) return;
      if (!response.ok) throw new Error(body.message ?? `HTTP ${response.status}`);
      this.remember(body);
      this.result = { query, data: body };
    } catch (error) {
      if (!signal.aborted) this.error = error instanceof Error ? error.message : String(error);
    }
  }

  private remember(data: InsightsData) {
    const counts = new Map<string, number>();
    for (const { projectName, harness, model } of data.v4Explorer.records) {
      if (projectName) this.known.project.add(projectName);
      this.known.harness.add(harness);
      if (model) counts.set(model, (counts.get(model) ?? 0) + 1);
    }
    // A selected model's counts cannot refresh the ranking of known models.
    for (const [model, n] of counts) if (!data.filters.model || !this.known.model.has(model)) this.known.model.set(model, n);
    this.options = {
      project: [...this.known.project].sort((a, b) => a.localeCompare(b)),
      harness: [...this.known.harness].sort(),
      model: [...this.known.model].filter(([m]) => !m.startsWith("<") && m !== unknownModel)
        .sort(([a, n], [b, k]) => k - n || a.localeCompare(b)).map(([m]) => m),
    };
  }

  private filter(key: FilterKey, name: (value: string) => string) {
    const current = this.params.get(key) ?? "";
    const values = this.options[key].filter((value) => key !== "model" || !this.focus || (this.known.model.get(value) ?? 0) > 5);
    if (current && !values.includes(current)) values.unshift(current);
    return { current, options: values.map((value) => ({ value, label: name(value) })),
      change: (event: Event & { currentTarget: HTMLSelectElement }) => this.set(key, event.currentTarget.value) };
  }

  set = (key: string, value: string | null) => {
    const next = new URL(page.url.href);
    if (value) next.searchParams.set(key, value);
    else next.searchParams.delete(key);
    void goto(next, { replace: true });
  };
  selectView = (id: ViewId) => this.set("view", id === "v1" ? null : id);
  selectWindow = (window: InsightWindow) => this.set("window", window === "30d" ? null : window);
  selectSample = (sample: string) => this.set("n", sample === "all" ? "alle" : null);
  open = (ids: string[]) => { if (ids.length) this.drawer = { ids, key: (this.drawer?.key ?? 0) + 1 }; };
  close = () => { this.drawer = undefined; };
}
