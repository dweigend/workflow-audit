import { loadFlythrough, loadTab } from './engine.server.js';
import type { LayoutServerLoad } from './$types';

/** Filter options for the bar and, with `?thread=`, the Flythrough of that thread. */
export const load: LayoutServerLoad = async ({ url }) => {
	const thread = url.searchParams.get('thread');
	const [{ source, ...filters }, fly] = await Promise.all([
		loadTab('filters', url),
		thread ? loadFlythrough(thread) : null
	]);
	return { source, filters, flythrough: fly?.flythrough ?? null };
};
