/**
 * Generic number and date formatters for German-locale pages. No words: units and labels
 * are written in the page. Shared by the route views, so every tab formats the same way.
 */
const LOCALE = 'de-DE';

const integer = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 0 });
const percent = new Intl.NumberFormat(LOCALE, { style: 'percent', maximumFractionDigits: 0 });
const signed = new Intl.NumberFormat(LOCALE, { style: 'percent', signDisplay: 'exceptZero' });
const day = new Intl.DateTimeFormat(LOCALE, { day: '2-digit', month: '2-digit' });
const time = new Intl.DateTimeFormat(LOCALE, { timeStyle: 'short' });
const date = new Intl.DateTimeFormat(LOCALE, { dateStyle: 'short', timeStyle: 'short' });

const decimal = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 2 });

/** 1.234 */
export const formatNumber = (value: number) => integer.format(value);

/** 0.27 → 27 % */
export const formatPercent = (ratio: number) => percent.format(ratio);

/** Epoch milliseconds → 10.12.26, 14:02 */
export const formatDate = (ms: number) => date.format(ms);

/** Epoch milliseconds → 10.12. or 14:02 (time axes) */
export const formatDay = (ms: number) => day.format(ms);
export const formatTime = (ms: number) => time.format(ms);

/** 0.04 → +4 % (a difference of two ratios) */
export const formatDelta = (ratio: number) => signed.format(ratio);

/** 150000 → 150k */
export const formatTokens = (tokens: number) => `${integer.format(tokens / 1000)}k`;

/** 0.4056 → 0,41 */
export const formatDecimal = (value: number) => decimal.format(value);

/** A proportion `k / n` with its interval, every part formatted. */
export const rate = (r: Record<'k' | 'n' | 'rate' | 'low' | 'high', number>) => ({
	value: formatPercent(r.rate),
	low: formatPercent(r.low),
	high: formatPercent(r.high),
	k: formatNumber(r.k),
	n: formatNumber(r.n)
});
