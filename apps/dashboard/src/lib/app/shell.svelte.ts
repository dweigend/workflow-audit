import { afterNavigate } from '$app/navigation';
import { IsMobile } from '#lib/hooks/is-mobile.svelte.js';

/**
 * Shared shell state behind +layout.svelte: the phone menu (bottom drawer below md; desktop
 * shows the sidebar). The app's `LayoutView` (src/routes/layout.svelte.ts) extends it with
 * its menu entries and app-wide state, so create it during component init (script top level).
 */
export class ShellView {
	/** Below Tailwind `md` (768 px), where the drawer replaces the sidebar. */
	#phone = new IsMobile();

	/**
	 * Phone menu drawer, bound to `Drawer.Root`. Deliberately a writable `$derived` (the
	 * Svelte-documented reset idiom): the trigger and the drawer assign it like `$state`,
	 * and it re-evaluates to `false` whenever `#phone` changes, i.e. when the viewport
	 * crosses `md`, so a drawer left open while resizing releases its scroll and focus lock.
	 * An `$effect` writing `$state` would do the same one tick later and less visibly.
	 */
	menuOpen = $derived.by(() => {
		void this.#phone.current;
		return false;
	});

	/** Registers a navigation hook that closes the phone menu. */
	constructor() {
		afterNavigate(() => (this.menuOpen = false));
	}
}
