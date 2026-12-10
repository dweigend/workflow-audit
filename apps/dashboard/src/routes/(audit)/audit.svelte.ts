import { goto } from '$app/navigation';
import { page } from '$app/state';
import { keep } from '#lib/state/selection.js';
import type { LayoutData } from './$types';
import type { Source } from './payload.js';

/** Select value for "no filter"; the URL then carries no such param. */
const ANY = '*';

/**
 * State of the audit group layout: filter bar and source alerts. The URL is the only store:
 * every control navigates to a new URL, the loads read it back.
 */
export class AuditView {
	readonly #data: () => LayoutData;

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
