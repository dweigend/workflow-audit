import { formatTokens } from "#lib/metrics.ts";
import { withDataset } from "#lib/server/dataset.ts";
import type { PageServerLoad } from "./$types";

const pageSize = 50;

export const load: PageServerLoad = ({ url }) => withDataset((dataset) => {
  const query = url.searchParams.get("q")?.trim() ?? "";
  const needle = query.toLowerCase();
  const harness = url.searchParams.get("harness") ?? "";
  const threads = dataset.threads();
  const options = [...new Set(threads.map((row) => row.harness))].sort();
  const matching = threads.filter((row) =>
    (!harness || harness === row.harness) && `${row.title} ${row.threadId}`.toLowerCase().includes(needle),
  ).sort((a, b) => b.startedAtMs - a.startedAtMs || a.threadId.localeCompare(b.threadId));
  const last = Math.max(1, Math.ceil(matching.length / pageSize));
  const page = Math.min(last, Math.max(1, Math.floor(Number(url.searchParams.get("page"))) || 1));
  const pageHref = (number: number) => `?${new URLSearchParams({ q: query, harness, page: String(number) })}`;
  return {
    source: dataset.source,
    query, harness, options, count: matching.length,
    previous: page > 1 ? pageHref(page - 1) : null,
    next: page < last ? pageHref(page + 1) : null,
    rows: matching.slice((page - 1) * pageSize, page * pageSize).map((row) => {
      const tokens = dataset.threadTokens(row.threadId);
      const total = tokens.cache + tokens.fresh + tokens.output;
      return { ...row, href: `/threads/${encodeURIComponent(row.threadId)}`, tokens, total, formattedTotal: formatTokens(total) };
    }),
  };
});
