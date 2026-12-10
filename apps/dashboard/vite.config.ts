/**
 * App-specific: only the adapter and, behind an API server, `serverUi(adapter, { api })`.
 * Standalone app (this repo): adapter-bun, served with `bun build/index.js`. SPA behind an
 * existing Bun server: adapter-static, see README.
 */
import adapter from '@sveltejs/adapter-bun';
import { defineConfig } from 'vite';
import { serverUi } from './vite.shared.js';

export default defineConfig({
	plugins: serverUi(adapter())
});
