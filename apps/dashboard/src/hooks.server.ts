import type { Handle } from '@sveltejs/kit/hooks';

/** Loopback hosts, plus `WORKFLOW_AUDIT_ALLOWED_HOSTS` (comma-separated), guard against DNS rebinding. */
const allowed = new Set([
	'localhost',
	'127.0.0.1',
	'[::1]',
	...(process.env.WORKFLOW_AUDIT_ALLOWED_HOSTS ?? '')
		.toLowerCase()
		.split(',')
		.map((host) => host.trim())
		.filter(Boolean)
]);

export const handle: Handle = ({ event, resolve }) => {
	const host = event.request.headers.get('host')?.toLowerCase() ?? '';
	const name = /^(\[[0-9a-f:.]+\]|[a-z0-9_.-]+)(?::\d+)?$/.exec(host)?.[1];
	return name && allowed.has(name) ? resolve(event) : new Response(null, { status: 403 });
};
