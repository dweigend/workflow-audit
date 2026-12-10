import { MediaQuery } from 'svelte/reactivity';

/**
 * Below Tailwind 4 `md:` (`width >= 48rem`), as its exact complement. server-ui patch:
 * no pixel breakpoint (`max-width: 767px` leaves a gap at fractional widths). Media-query
 * `rem` is the browser default (16 px), not the 14 px root, so 48rem is 768 px.
 */
export class IsMobile extends MediaQuery {
	constructor() {
		super('(width < 48rem)');
	}
}
