/**
 * Generic number and date formatters for German-locale pages. No words: units and labels
 * are written in the page. Shared by the route views, so every tab formats the same way.
 */
const LOCALE = 'de-DE';

const integer = new Intl.NumberFormat(LOCALE, { maximumFractionDigits: 0 });
const percent = new Intl.NumberFormat(LOCALE, { style: 'percent', maximumFractionDigits: 0 });
const date = new Intl.DateTimeFormat(LOCALE, { dateStyle: 'short', timeStyle: 'short' });

/** 1.234 */
export const formatNumber = (value: number) => integer.format(value);

/** 0.27 → 27 % */
export const formatPercent = (ratio: number) => percent.format(ratio);

/** Epoch milliseconds → 10.12.26, 14:02 */
export const formatDate = (ms: number) => date.format(ms);
