import { resolve } from '$app/paths';
import { page } from '$app/state';
import { createContext } from 'svelte';
import { isCurrentRoute } from '#lib/app/route.js';
import { ShellView } from '#lib/app/shell.svelte.js';

const [getLinks, setLinks] = createContext<LayoutView['links']>();
export { getLinks };

/** Search params every audit tab shares; a tab switch keeps them. */
const FILTERS = ['window', 'project', 'harness', 'model'] as const;

/**
 * App-specific shell state for +layout.svelte, on top of the shared `ShellView` (phone menu).
 * Holds the menu entries and the app-wide link builders (`links`), published with a
 * `createContext()` setter so every audit view reads them instead of building URLs itself.
 */
export class LayoutView extends ShellView {
	/** The current filters as `?…` (empty outside the audit tabs or without filters). */
	filterQuery = $derived(this.#query(isCurrentRoute('/(audit)') ? FILTERS : []));

	href = $derived({
		reviews: `${resolve('/(audit)')}${this.filterQuery}`,
		context: `${resolve('/(audit)/context')}${this.filterQuery}`,
		worktrees: `${resolve('/(audit)/worktrees')}${this.filterQuery}`,
		files: `${resolve('/(audit)/files')}${this.filterQuery}`
	});

	/** The `(audit)` group root is `/`; a prefix match would mark it active on every tab. */
	active = $derived({
		reviews: page.route.id === '/(audit)',
		context: isCurrentRoute('/(audit)/context'),
		worktrees: isCurrentRoute('/(audit)/worktrees'),
		files: isCurrentRoute('/(audit)/files')
	});

	/** `aria-current` must be absent, not "false", on the other entries. */
	current = $derived({
		reviews: this.#page(this.active.reviews),
		context: this.#page(this.active.context),
		worktrees: this.#page(this.active.worktrees),
		files: this.#page(this.active.files)
	});

	/** App-wide link builders, published once for every audit view (`getLinks()`). */
	readonly links = {
		/** Current tab with its filters and `thread` set: opens the Flythrough. */
		threadHref: (id: string) => this.#with('thread', id),
		/** Current tab with its filters and `focus` set: the thread the tab charts. */
		focusHref: (id: string) => this.#with('focus', id)
	};

	constructor() {
		super();
		setLinks(this.links);
	}

	#with(key: string, id: string) {
		const params = new URLSearchParams(this.filterQuery);
		params.set(key, id);
		return `${page.url.pathname}?${params}`;
	}

	#query(keys: readonly string[]) {
		const params = new URLSearchParams();
		for (const key of keys) {
			const value = page.url.searchParams.get(key);
			if (value) params.set(key, value);
		}
		const query = params.toString();
		return query ? `?${query}` : '';
	}

	#page(active: boolean) {
		return active ? ('page' as const) : undefined;
	}
}
