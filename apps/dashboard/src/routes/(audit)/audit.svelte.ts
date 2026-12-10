import { goto } from '$app/navigation';
import { page } from '$app/state';
import { formatDate, formatNumber } from '#lib/format.js';
import { IsMobile } from '#lib/hooks/is-mobile.svelte.js';
import { keep } from '#lib/state/selection.js';
import { getLinks } from '../layout.svelte.js';
import type { LayoutData } from './$types';
import type { FlythroughPayload, Source } from './payload.js';

/** Select value for "no filter"; the URL then carries no such param. */
const ANY = '*';

type Item = FlythroughPayload['items'][number];

/** One Flythrough entry; owns its diff reveal so the button binds `onclick={item.toggle}`. */
class FlyItem {
	open = $state(false);
	toggle = () => (this.open = !this.open);
	readonly item: Item;
	readonly at;
	readonly lines;
	readonly added;
	readonly deleted;
	readonly tokens;

	constructor(item: Item) {
		this.item = item;
		this.at = formatDate(item.atMs);
		this.lines = item.linesAdded !== null || item.linesDeleted !== null;
		this.added = formatNumber(item.linesAdded ?? 0);
		this.deleted = formatNumber(item.linesDeleted ?? 0);
		this.tokens = item.contextTokens === null ? null : formatNumber(item.contextTokens);
	}
}

/**
 * State of the audit group layout: filter bar, source alerts and the Flythrough (`?thread=`). The URL is the only store:
 * every control navigates to a new URL, the loads read it back.
 */
export class AuditView {
	readonly #data: () => LayoutData;
	readonly #links = getLinks();
	readonly #phone = new IsMobile();

	constructor(data: () => LayoutData) {
		this.#data = data;
	}

	get #page() {
		return this.#data();
	}

	projects = $derived(this.#page.filters.projects);
	harnesses = $derived(this.#page.filters.harnesses);
	models = $derived(this.#page.filters.models);

	/** Layout and tab sources combined: a tab's own engine call can fail on its own. */
	source = $derived.by((): Source => {
		const own = this.#page.source;
		const tab: Source = page.data.source ?? own;
		return {
			fixture: own.fixture || tab.fixture,
			noStore: own.noStore || tab.noStore,
			backfillRequired: own.backfillRequired || tab.backfillRequired,
			engineFailed: own.engineFailed || tab.engineFailed
		};
	});

	/** The open Flythrough, or null; dates, numbers and links prepared for the page. */
	fly = $derived.by(() => {
		const fly = this.#page.flythrough;
		if (!fly) return null;
		return {
			...fly,
			started: formatDate(fly.startedAtMs),
			noSidecar: !fly.sidecar,
			linked: fly.linked.map((l) => ({ ...l, href: this.#links.threadHref(l.threadId) })),
			items: fly.items.map((item) => new FlyItem(item))
		};
	});

	/** Desktop docks the Flythrough beside the tab; phones show it in a bottom drawer. */
	docked = $derived(this.fly !== null && !this.#phone.current);
	/** Writable: `Drawer.Root` binds it; it follows `?thread=` and the viewport again. */
	drawerOpen = $derived(this.fly !== null && this.#phone.current);

	/** The current URL without `thread`: keeps the filters and the tab's own params. */
	closeHref = $derived.by(() => {
		const params = new URLSearchParams(page.url.search);
		params.delete('thread');
		const query = params.toString();
		return query ? `${page.url.pathname}?${query}` : page.url.pathname;
	});

	/** Closing the drawer (button, Escape, swipe) drops `thread` from the URL. */
	drawerChanged = (open: boolean) => {
		if (!open) goto(this.closeHref, { reset: false });
	};

	get window() {
		return page.url.searchParams.get('window') ?? '30d';
	}
	set window(next: string) {
		this.#set('window', keep(next, this.window));
	}

	get project() {
		return this.#param('project');
	}
	set project(next: string) {
		this.#set('project', next);
	}
	projectName = $derived(this.projects.find((p) => p.key === this.project)?.name ?? this.project);
	anyProject = $derived(this.project === ANY);

	get harness() {
		return this.#param('harness');
	}
	set harness(next: string) {
		this.#set('harness', next);
	}
	anyHarness = $derived(this.harness === ANY);

	get model() {
		return this.#param('model');
	}
	set model(next: string) {
		this.#set('model', next);
	}
	anyModel = $derived(this.model === ANY);

	#param(key: string) {
		return page.url.searchParams.get(key) || ANY;
	}

	#set(key: string, value: string) {
		const url = new URL(page.url.href);
		if (value && value !== ANY) url.searchParams.set(key, value);
		else url.searchParams.delete(key);
		if (url.search !== page.url.search) goto(url, { reset: false });
	}
}
