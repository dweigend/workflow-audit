import type { ThreadSummary } from "@workflow-audit/contracts";
import { dayMs, dayOf } from "#lib/metrics.ts";
import type { DailyCommits, DailyHarnessMetrics, StartupOverhead } from "#lib/types.ts";

const dayCount = 28;

/** Small deterministic PRNG so the demo renders identically on every checkout. */
function mulberry32(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

interface HarnessProfile {
  base: number;
  cache: number;
  waste: number;
  startup: Omit<StartupOverhead, "harness" | "overBudget">;
}

const profiles: HarnessProfile[] = [
  {
    base: 1_400_000,
    cache: 0.72,
    waste: 0.08,
    startup: { instructionTokens: 900, skillTokens: 620, mcpSchemaTokens: 1400, mcpToolCount: 18, budgetTokens: 2500 },
  },
  {
    base: 900_000,
    cache: 0.55,
    waste: 0.14,
    startup: { instructionTokens: 600, skillTokens: 380, mcpSchemaTokens: 700, mcpToolCount: 9, budgetTokens: 2500 },
  },
  {
    base: 420_000,
    cache: 0.38,
    waste: 0.21,
    startup: { instructionTokens: 1200, skillTokens: 240, mcpSchemaTokens: 2300, mcpToolCount: 31, budgetTokens: null },
  },
];

/**
 * Synthetic daily series for the public demo. Harness names come from the
 * fixtures and are padded with neutral example names; the UI marks the series as synthetic.
 */
export function demoSeries(threads: ThreadSummary[]): {
  endDay: string;
  harnesses: string[];
  daily: DailyHarnessMetrics[];
  commits: DailyCommits[];
  startup: StartupOverhead[];
} {
  const named = [...new Set(threads.map((t) => t.harness))];
  const harnesses = [...named, "example-harness-b", "example-harness-c"].slice(0, profiles.length);
  const end = Math.max(...threads.map((t) => t.startedAtMs));
  const random = mulberry32(7);
  const daily: DailyHarnessMetrics[] = [];
  const commits: DailyCommits[] = [];

  for (let offset = dayCount - 1; offset >= 0; offset -= 1) {
    const day = dayOf(end - offset * dayMs);
    const weekday = new Date(`${day}T00:00:00Z`).getUTCDay();
    const load = weekday === 0 || weekday === 6 ? 0.35 : 1;
    harnesses.forEach((harness, index) => {
      const p = profiles[index]!;
      // A regression midway through the window makes the waste trend visible.
      const drift = offset < 10 && index === 1 ? 0.12 : 0;
      const totalTokens = Math.round(p.base * load * (0.7 + random() * 0.6));
      const inputTokens = Math.round(totalTokens * 0.93);
      const cacheRead = Math.round(inputTokens * Math.max(0.05, p.cache - drift + (random() - 0.5) * 0.1));
      const waste = Math.round(totalTokens * Math.max(0, p.waste + drift + (random() - 0.5) * 0.06));
      daily.push({ day, harness, totalTokens, inputTokens, cacheReadTokens: cacheRead, scoredTokens: totalTokens, wasteTokens: waste });
    });
    commits.push({ day, integratedCommits: Math.max(1, Math.round(load * 9 + random() * 5)) });
  }
  const startup = harnesses.map((harness, index) => {
    const s = profiles[index]!.startup;
    const overBudget = s.budgetTokens !== null && s.instructionTokens + s.skillTokens + s.mcpSchemaTokens > s.budgetTokens;
    return { harness, ...s, overBudget };
  });
  return { endDay: dayOf(end), harnesses, daily, commits, startup };
}
