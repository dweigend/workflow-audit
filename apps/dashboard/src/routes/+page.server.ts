import { loadDataset } from "#lib/server/dataset.ts";
import type { PageServerLoad } from "./$types";

export const load: PageServerLoad = async () => ({ overview: (await loadDataset()).overview() });
