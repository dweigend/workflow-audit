import { scaleTime } from 'd3-scale';
import type { ChartConfig } from '#lib/components/ui/chart/index.js';
import { formatDate, formatDay, formatNumber, formatTime } from '#lib/format.js';
import { getLinks } from '../../layout.svelte.js';
import type { PageData } from './$types';

/** Exception to "no UI copy in .ts": LayerChart reads series labels from this config. */
const config = {
	plain: { label: 'allein' },
	overlap: { label: 'gleichzeitig' },
	sameFile: { label: 'gleiche Datei' }
} satisfies ChartConfig;

/** Worktrees tab: worktrees to close, the write bursts per lane and where they overlap. */
export class WorktreesView {
	readonly #data: () => PageData;
	readonly #links = getLinks();

	constructor(data: () => PageData) {
		this.#data = data;
	}

	get #page() {
		return this.#data();
	}

	readonly config = config;
	alert = $derived(this.#page.zombies.length + this.#page.readOnly.length > 0);
	empty = $derived(!this.alert && !this.#page.bursts.length && !this.#page.overlaps.length);
	coverage = $derived({
		worktreeThreads: formatNumber(this.#page.coverage.worktreeThreads),
		repos: formatNumber(this.#page.coverage.repos)
	});
	capped = $derived(this.#page.capped);

	zombies = $derived(
		this.#page.zombies.map((z) => ({
			...z,
			age: formatNumber(z.ageHours),
			flyHref: z.threadId ? this.#links.threadHref(z.threadId) : null
		}))
	);

	readOnly = $derived(
		this.#page.readOnly.map((r) => ({
			...r,
			place: [r.repoName, r.branch].filter(Boolean).join(' · '), // native threads have no branch
			started: formatDate(r.startedAtMs),
			flyHref: this.#links.threadHref(r.threadId)
		}))
	);

	/** The engine names a lane by its thread id; long names become `T1`, `T2`, … on axis and table. */
	#lanes = $derived(
		new Map(
			[
				...new Set([
					...this.#page.bursts.map((b) => b.lane),
					...this.#page.overlaps.flatMap((o) => [o.laneA, o.laneB])
				])
			].map((lane, i) => [lane, lane.length > 6 ? `T${i + 1}` : lane])
		)
	);

	overlaps = $derived(
		this.#page.overlaps.map((o) => ({
			...o,
			start: formatDate(o.startMs),
			end: formatDate(o.endMs),
			lanes: [
				{ name: this.#lanes.get(o.laneA), href: this.#links.threadHref(o.threadA) },
				{ name: this.#lanes.get(o.laneB), href: this.#links.threadHref(o.threadB) }
			]
		}))
	);

	partitur = $derived(this.#partitur());

	#partitur() {
		const { bursts } = this.#page;
		const span =
			Math.max(...bursts.map((b) => b.endMs)) - Math.min(...bursts.map((b) => b.startMs));
		// A single write has no duration; give every bar a width that stays visible.
		const sessions = bursts.map((b) => ({
			...b,
			lane: this.#lanes.get(b.lane),
			kind: b.sameFile ? 'sameFile' : b.overlap ? 'overlap' : 'plain',
			endMs: Math.max(b.endMs, b.startMs + span / 300)
		}));
		const format = span > 172_800_000 ? formatDay : formatTime; // two days
		return {
			data: sessions,
			x: ['startMs', 'endMs'],
			y: 'lane',
			orientation: 'horizontal' as const,
			xScale: scaleTime(),
			padding: { top: 8, right: 16, bottom: 64, left: 48 },
			props: {
				// No outline: it would paint over bars that are only a few pixels wide.
				bars: { radius: 0, rounded: 'none' as const, strokeWidth: 0 },
				xAxis: { tickLength: 10, format: (v: Date) => format(v.getTime()) }
			},
			seriesLayout: 'overlap' as const,
			series: (['plain', 'overlap', 'sameFile'] as const).map((key) => ({
				key,
				label: config[key].label,
				value: ['startMs', 'endMs'],
				color: `var(--color-${key})`,
				data: sessions.filter((s) => s.kind === key)
			}))
		};
	}
}
