import { page } from '$app/state';

/** State of the app error page (+error.svelte); titles are written in the page. */
export class ErrorView {
	status = $derived(page.status);
	notFound = $derived(page.status === 404);
	serverError = $derived(page.status === 500);
	/** Kit's own 404 text is English and only repeats the title; other errors keep their message. */
	message = $derived(this.notFound ? '' : (page.error?.message ?? ''));
}
