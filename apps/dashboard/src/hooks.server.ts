import type { Handle } from "@sveltejs/kit/hooks";

const allowedHosts = new Set([
  "localhost",
  "127.0.0.1",
  "[::1]",
  ...(process.env.WORKFLOW_AUDIT_ALLOWED_HOSTS ?? "").toLowerCase().split(",").map((host) => host.trim()).filter(Boolean),
]);

export const handle: Handle = ({ event, resolve }) => {
  const host = event.request.headers.get("host")?.toLowerCase() ?? "";
  const hostname = /^(\[[0-9a-f:.]+\]|[a-z0-9_.-]+)(?::\d+)?$/.exec(host)?.[1];
  if (!hostname || !allowedHosts.has(hostname)) return new Response("Forbidden", { status: 403 });
  return resolve(event);
};
