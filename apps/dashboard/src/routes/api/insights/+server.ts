import { json } from "@sveltejs/kit";
import { loadInsights, parseInsightFilters } from "#lib/server/insights.ts";
import type { RequestHandler } from "./$types";

export const GET: RequestHandler = async ({ url }) => {
  const filters = parseInsightFilters(url.searchParams);
  if (!filters) return json({ message: "window must be 7d, 30d, 90d, or all" }, { status: 400 });
  return json(await loadInsights(filters), { headers: { "cache-control": "no-store" } });
};
