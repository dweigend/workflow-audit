import { withDataset } from "#lib/server/dataset.ts";
import type { PageServerLoad } from "./$types";

export const load: PageServerLoad = async () => ({ overview: await withDataset((dataset) => dataset.overview()) });
