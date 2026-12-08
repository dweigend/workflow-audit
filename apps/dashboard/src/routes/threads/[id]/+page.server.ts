import { error } from "@sveltejs/kit";
import { deepLinkFor } from "#lib/server/config.ts";
import { loadDataset } from "#lib/server/dataset.ts";
import type { ThreadDetail } from "#lib/types.ts";
import type { PageServerLoad } from "./$types";

export const load: PageServerLoad = async ({ params }): Promise<{ detail: ThreadDetail }> => {
  const dataset = await loadDataset();
  const detail = dataset.thread(params.id);
  if (!detail) error(404, `No graph for thread ${params.id}`);
  return { detail: { ...detail, source: dataset.source, deepLink: deepLinkFor(params.id, process.env) } };
};
