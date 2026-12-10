/**
 * server-ui build setup shared by every davidserver UI. Copy verbatim; the app's
 * vite.config.ts only picks the SvelteKit adapter and, behind an API server, the dev
 * API origin, and passes both to `serverUi`.
 */
import tailwindcss from '@tailwindcss/vite';
import type { Adapter } from '@sveltejs/kit';
import { sveltekit } from '@sveltejs/kit/vite';
import { copyFileSync, mkdirSync } from 'node:fs';
import type { PluginOption } from 'vite';

/** src/error.html cannot use app.css; it loads this standalone copy of src/styles/error.css. */
const errorCss: PluginOption = {
	name: 'server-ui-error-css',
	buildStart() {
		mkdirSync('static', { recursive: true });
		copyFileSync('src/styles/error.css', 'static/error.css');
	}
};

interface Options {
	/** Dev only: origin of the app's API server; `vite dev` proxies `/api` there and sends
	 *  that origin as `Origin`, so a server that accepts only its own origin answers. */
	api?: string;
}

/**
 * Build and dev settings: no `data:` URLs for assets (a CSP with `font-src 'self'` would
 * block the inlined JetBrains Mono subsets), plus the optional `/api` dev proxy.
 */
const settings = ({ api }: Options): PluginOption => ({
	name: 'server-ui-settings',
	config: () => ({
		build: { assetsInlineLimit: 0 },
		server: api
			? { proxy: { '/api': { target: api, changeOrigin: true, headers: { origin: api } } } }
			: {}
	})
});

/**
 * All Vite plugins of a server-ui app: error.css copy, CSP-safe assets, optional `/api` dev
 * proxy, Tailwind 4, SvelteKit with runes.
 */
export function serverUi(adapter: Adapter, options: Options = {}): PluginOption[] {
	return [
		errorCss,
		settings(options),
		tailwindcss(),
		sveltekit({
			compilerOptions: {
				// Force runes mode for the project, except for libraries. Can be removed in svelte 6.
				runes: ({ filename }) =>
					filename.split(/[/\\]/).includes('node_modules') ? undefined : true
			},
			adapter
		})
	];
}
