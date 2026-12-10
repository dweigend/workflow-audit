import { defineConfig } from '@playwright/test';

// Tests run against the app's real production server, not vite preview. Every app defines
// `serve:test` in package.json: build, then serve the build on 127.0.0.1:5182.
export default defineConfig({
	webServer: {
		command: 'bun run serve:test',
		port: 5182,
		reuseExistingServer: false
	},
	use: { baseURL: 'http://127.0.0.1:5182', viewport: { width: 1440, height: 900 } },
	testMatch: '**/*.e2e.{ts,js}'
});
