import { error } from "@sveltejs/kit";
import { deepLinkFor } from "#lib/server/config.ts";
import { withDataset } from "#lib/server/dataset.ts";
import type { ThreadDetail } from "#lib/types.ts";
import type { PageServerLoad } from "./$types";

export const load: PageServerLoad = async ({ params }): Promise<{ detail: ThreadDetail }> => {
  const detail = await withDataset((dataset) => {
    const found = dataset.thread(params.id);
    return found && { ...found, source: dataset.source, deepLink: deepLinkFor(params.id, process.env) };
  });
  if (!detail) error(404, `No graph for thread ${params.id}`);
  return { detail };
};
