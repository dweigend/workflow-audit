import type { ChartConfig } from '#lib/components/ui/chart/index.js';
import { areaChart } from '#lib/dataviz/frame.js';
import { formatDelta, formatNumber, formatPercent, formatTokens } from '#lib/format.js';
import { getLinks } from '../../layout.svelte.js';
import type { PageData } from './$types';
import type { Band, Contrast, Signal } from './context.js';

/** Exception to "no UI copy in .ts": LayerChart reads series labels from this config. */
const config = {
	toolResults: { label: 'Tool-Ergebnisse' },
	assistantOutput: { label: 'Assistenten-Ausgabe' },
	unattributed: { label: 'nicht zugeordnet' }
} satisfies ChartConfig;

const SIGNALS: Signal[] = ['failure', 'errorRepeat', 'exactRetry'];
const NONE = { threadsAffected: 0, callsAbove: 0, crossings: 0 };

/** null is "not measurable", never 0. */
const ratio = (v: number | null, format = formatPercent) => (v === null ? '–' : format(v));

type Text<K extends string> = Record<K, string>;
const numbers = <K extends string>(o: Record<K, number>) =>
	Object.fromEntries(Object.entries<number>(o).map(([k, v]) => [k, formatNumber(v)])) as Text<K>;

/** Kontext tab: bands per clock, 150k contrasts, sediment of one thread, threshold simulation. */
export class ContextView {
	readonly #data: () => PageData;
	readonly #links = getLinks();

	constructor(data: () => PageData) {
		this.#data = data;
	}

	get #page() {
		return this.#data();
	}

	readonly config = config;
	threshold = $state(150_000);

	empty = $derived(this.#page.coverage.threads === 0);
	coverage = $derived(numbers(this.#page.coverage));

	clocks = $derived(
		(['direct', 'native'] as const).map((clock) => ({
			direct: clock === 'direct',
			bands: this.#page.bands[clock].map((b) => this.#band(b)),
			contrasts: SIGNALS.map((s) => this.#contrast(s, this.#page.contrasts[clock][s]))
		}))
	);

	simulation = $derived({
		threshold: formatTokens(this.threshold),
		...numbers<keyof typeof NONE>(
			this.#page.simulation.find((r) => r.thresholdTokens === this.threshold) ?? NONE
		)
	});

	focused = $derived(this.#page.threads.find((t) => t.threadId === this.#page.sediment?.threadId));

	sediment = $derived(this.#sediment());

	threads = $derived(
		this.#page.threads.map((t) => ({
			...t,
			peak: formatTokens(t.peakTokens),
			focused: t === this.focused,
			focusHref: this.#links.focusHref(t.threadId),
			flyHref: this.#links.threadHref(t.threadId)
		}))
	);

	#band(b: Band) {
		const lower = formatTokens(b.lowerTokens);
		return {
			range: b.upperTokens === null ? `${lower}+` : `${lower}–${formatTokens(b.upperTokens)}`,
			...numbers({ sessions: b.sessions, toolCalls: b.toolCalls }),
			rates: SIGNALS.map((s) => ({
				key: s,
				...numbers({ k: b[s].k, n: b[s].n }),
				value: ratio(b[s].rate),
				low: ratio(b[s].low),
				high: ratio(b[s].high)
			}))
		};
	}

	#contrast(signal: Signal, c: Contrast) {
		return {
			key: signal,
			failure: signal === 'failure',
			errorRepeat: signal === 'errorRepeat',
			boundary: formatTokens(c.boundaryTokens),
			pairs: formatNumber(c.nPairs),
			sparse: c.sparse,
			earlier: ratio(c.earlierMean),
			later: ratio(c.laterMean),
			delta: ratio(c.meanDelta, formatDelta),
			low: ratio(c.ciLow, formatDelta),
			high: ratio(c.ciHigh, formatDelta)
		};
	}

	#sediment() {
		const points = (this.#page.sediment?.points ?? []).map((p, i) => ({ ...p, turn: i + 1 }));
		const base = areaChart({
			data: points,
			x: 'turn',
			y: 'toolResults',
			series: (['toolResults', 'assistantOutput', 'unattributed'] as const).map((key) => ({
				key,
				label: config[key].label
			}))
		});
		return {
			...base,
			// A stacked area reads each layer from `value`; without it every layer draws `y`.
			series: base.series.map((s) => ({ ...s, value: s.key })),
			padding: { ...base.padding, bottom: 64 },
			props: { ...base.props, yAxis: { format: formatTokens } },
			// A stack is not clipped by yDomain: room for the tallest stack and the slider's maximum.
			yDomain: [0, Math.max(200_000, ...points.map((p) => p.totalTokens + p.overAttributed))]
		};
	}
}
