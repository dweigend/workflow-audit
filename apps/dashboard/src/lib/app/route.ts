import { page } from '$app/state';

/**
 * True when `path` is the current route or one of its nested routes.
 * `/` only matches itself. Reads `page`, so it is reactive inside `$derived`.
 */
export function isCurrentRoute(path: string): boolean {
	const current = page.route.id ?? page.url.pathname;
	return path === '/' ? current === '/' : current === path || current.startsWith(`${path}/`);
}
