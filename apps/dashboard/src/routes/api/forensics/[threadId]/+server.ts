import { json } from "@sveltejs/kit";
import { loadForensics } from "#lib/server/insights.ts";
import type { RequestHandler } from "./$types";

export const GET: RequestHandler = async ({ params }) => {
  const thread = await loadForensics(params.threadId);
  return json(thread ?? { message: "Thread not found" }, {
    status: thread ? 200 : 404, headers: { "cache-control": "no-store" },
  });
};
