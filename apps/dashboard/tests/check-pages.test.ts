/**
 * Behaviour of scripts/check-pages.ts on a fixture tree (the negative fixture) with one
 * instance of every rule violation (written to a temp dir; one array entry per line), and on this repo.
 * Run with `bun test tests/check-pages.test.ts`.
 */
import { afterAll, beforeAll, expect, test } from 'bun:test';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { checkProject } from '../scripts/check-pages.ts';

const ui = 'src/lib/components/ui';

const tree: Record<string, string[]> = {
	'package.json': ['{ "imports": { "#lib/*": "./src/lib/*" } }'],
	// Stylesheets count only when src/app.css imports them; only selector classes count.
	'src/app.css': ["@import './styles/app.css';"],
	'src/styles/app.css': [
		'@import url(./reset.css) layer(base.extra);',
		'/* .commented {} */',
		'@layer layout {',
		"\t.page-title[data-x='.quoted'] { color: #fff; }", // 4: colour literal
		'\t.tinted { @apply p-[3px] md:bg-red-500 text-[13px] !shadow-sm; }', // 5: three utilities
		"\t[data-slot='popover-content'] { box-shadow: 0 0 1px; }", // 6: unscoped, box-shadow
		"\t.tinted [data-slot='input'] { border-radius: 0; filter: brightness(1.2); }",
		'\t.hazy { backdrop-filter: blur(4px); font-size: 13px; }', // 8
		'}',
		'.loose {}' // 10: outside @layer layout
	],
	'src/styles/unused.css': ['@layer layout { .orphan {} }'],
	// error.css styles src/error.html only; its classes are not page classes, its colours
	// must be theme.css token values.
	'src/styles/error.css': ['.only-error { color: #123456; }'],
	// Route-folder TS: keyed context, getter read once, view created in a handler.
	'src/routes/views.ts': [
		"import { setContext } from 'svelte';",
		'export type Row = { id: string };',
		'export class PageView {',
		'\tid: string;',
		'\tconstructor(data: () => Row) {',
		'\t\tthis.id = data().id;', // 6
		"\t\tsetContext('page', this);", // 7
		'\t}',
		'\topen = () => new DetailView();', // 9
		'}',
		'class DetailView {}'
	],
	// Route-folder component: page contract, and no copy (only page files carry copy).
	'src/routes/other/Panel.svelte': [
		'<script lang="ts">',
		"\tconst words = 'Versteckt';",
		'\tconst closeLabel = words;', // 3
		'</script>',
		'<p aria-label="Schließen">Hochladen</p>', // 5
		'<i>★</i>' // 6
	],
	// Page contract: script shape, expressions, class text, styles.
	'src/routes/+page.svelte': [
		'<script lang="ts">',
		"\timport { Button } from '#lib/components/ui/button/index.js';",
		"\timport { pickView } from './views.js';",
		'',
		'\tconst view = new (pickView())();', // 5: callee is not an imported name
		'\tlet count = 1;', // 6
		'</script>',
		'',
		'<h1 class="page-title {view.extra}">Seite</h1>', // 9
		'<p class="missing">{view.count + 1}</p>', // 10
		'<Button onclick={() => view.save()}>Speichern</Button>', // 11
		'',
		'<style>p { color: red; }</style>' // 13
	],
	'src/routes/other/+page.svelte': [
		'<script lang="ts">',
		"\timport { SvelteMap } from 'svelte/reactivity';",
		'\tconst view = new Map();', // 3: global, not imported
		'\tconst map = new SvelteMap();', // 4: not from ./ or #lib
		'</script>',
		'<h1 class="page-title" tabindex={-1}>{view.size}{!0}</h1>', // 6: `!0`
		'{#snippet x(a = Math.random())}{a}{/snippet}', // 7
		"{#snippet y({ ['k']: k })}{k}{/snippet}" // 8
	],
	// Typed page props: `new View(() => data)` passes; everything else in here fails.
	'src/routes/typed/+page.svelte': [
		'<script module lang="ts">', // 1
		'\texport const prerender = true;',
		'</script>',
		'',
		'<script lang="ts">',
		"\timport type { PageProps } from './$types';",
		"\timport { PageView } from './view.js';",
		'',
		'\tlet { data }: PageProps = $props();',
		'\tconst view = new PageView(() => data);',
		'\tconst other = new PageView(() => data.items);', // 11: second view
		'</script>',
		'',
		'{@html view.raw}', // 14
		'{#each view.items as item (item.id)}{@const id = item.id}{@debug id}{/each}', // 15
		'{#snippet row(item: { id: string })}<i style="color: red" style:color={item.id}></i>{/snippet}', // 16
		'<p class:missing={view.flag} class:page-title={view.flag}>{@render row(view.first)}</p>' // 17
	],
	// View arguments must be prop getters; `$props()` defaults must be literals.
	'src/routes/args/+page.svelte': [
		'<script lang="ts">',
		"\timport { PageView } from './view.js';",
		'',
		'\tlet { id, size = Math.max(1, 2) } = $props();', // 4
		'\tconst view = new PageView(id, () => size);', // 5
		'</script>',
		'',
		'<p class="page-title commented quoted extra css only-error">{view.id}</p>' // 8
	],
	// Page-specific view under src/lib with a fixed button text and copy-named props.
	'src/lib/upload-panel.svelte': [
		'<script lang="ts">',
		"\timport { Button } from '#lib/components/ui/button/index.js';",
		'',
		'\tlet { onpick } = $props();',
		'</script>',
		'',
		'<Button onclick={onpick}>Hochladen</Button>', // 7
		"<Panel closeLabel=\"Close\" description={'Neue ' + 'Bilder'} />" // 8
	],
	// Copy in ui component markup, attributes and prop defaults.
	[`${ui}/search/search.svelte`]: [
		'<script lang="ts">',
		"\tlet { label, closeLabel = 'Schließen' } = $props();", // 2
		'</script>',
		'',
		'<input placeholder="Suchen" aria-label={\'Bild suchen\'} title={label} />', // 5
		'<span class="sr-only">{closeLabel}</span>',
		"{'Fertig'}" // 7
	],
	// Re-exports from src/routes placed under components/ui.
	[`${ui}/fake/index.ts`]: [
		"export { default as Panel } from '../../../../routes/panel.svelte';",
		"export * from '#lib/../routes/views.js';",
		"export type { Row } from '$lib/../routes/views.js';",
		"export { Button } from '#lib/components/ui/button/index.js';"
	],
	// Imports and copy in lib TS; `size`, `id`, `variant` are not copy names.
	'src/lib/state/loader.ts': [
		"import type { Row } from '/srv/app/src/routes/views.js';",
		'export const load = (name: string) => import(`./${name}.js`);',
		"export const routes = () => import('../../routes/views.js');",
		"export const dialog = { closeLabel: 'Close', size: 'sm' };",
		"export function open({ title = 'Untitled', id = 'x' } = {}) {",
		'\tconst mobileTitle = `Menü ${id}`;',
		'\treturn { title, mobileTitle, rows: [] as Row[] };',
		'}',
		'export class Panel {',
		"\tdescription = 'Displays the panel.';",
		"\tvariant = 'outline';",
		'}',
		"export type Picked = import('../../routes/views.js').Row;", // 13
		"const words = 'Hidden copy';",
		'export const label = words;', // 15: copy through a const
		"export const hint = { text: '→' };" // 16: symbols are copy too
	]
};

const routes = 'src/lib must not import from src/routes';
const copy = (what: string) =>
	`no UI copy outside page files (${what}); take it as a prop from the page`;
const script =
	'script may only import, read $props() or create one view imported from ./ or #lib (new View(() => prop))';
const undefinedClass = (c: string) => `class "${c}" is not defined in src/styles`;
const plain = 'expression must be a plain reference, prepare it in the view';
const snippet = 'snippet parameters are plain names or { a, b }';

const expected = [
	`${ui}/fake/index.ts:1 ${routes} ('../../../../routes/panel.svelte')`,
	`${ui}/fake/index.ts:2 ${routes} ('#lib/../routes/views.js')`,
	`${ui}/fake/index.ts:3 ${routes} ('$lib/../routes/views.js')`,
	`${ui}/search/search.svelte:2 ${copy("'closeLabel'")}`,
	`${ui}/search/search.svelte:5 ${copy('aria-label')}`,
	`${ui}/search/search.svelte:5 ${copy('placeholder')}`,
	`${ui}/search/search.svelte:7 ${copy('string in markup')}`,
	`src/lib/state/loader.ts:1 ${routes} ('/srv/app/src/routes/views.js')`,
	'src/lib/state/loader.ts:2 dynamic import() in src/lib needs a literal specifier',
	`src/lib/state/loader.ts:3 ${routes} ('../../routes/views.js')`,
	`src/lib/state/loader.ts:4 ${copy("'closeLabel'")}`,
	`src/lib/state/loader.ts:5 ${copy("'title'")}`,
	`src/lib/state/loader.ts:6 ${copy("'mobileTitle'")}`,
	`src/lib/state/loader.ts:7 ${copy("'mobileTitle'")}`, // shorthand of the const above
	`src/lib/state/loader.ts:10 ${copy("'description'")}`,
	`src/lib/state/loader.ts:13 ${routes} ('../../routes/views.js')`,
	`src/lib/state/loader.ts:15 ${copy("'label'")}`,
	`src/lib/state/loader.ts:16 ${copy("'text'")}`,
	`src/lib/upload-panel.svelte:7 ${copy("'Hochladen'")}`,
	`src/lib/upload-panel.svelte:8 ${copy('closeLabel')}`,
	`src/lib/upload-panel.svelte:8 ${copy('description')}`,
	`src/lib/upload-panel.svelte:8 ${plain}`,
	`src/routes/+page.svelte:5 ${script}`,
	`src/routes/+page.svelte:6 ${script}`,
	'src/routes/+page.svelte:9 class must be static text; use class:name={view.flag}',
	`src/routes/+page.svelte:10 ${undefinedClass('missing')}`,
	`src/routes/+page.svelte:10 ${plain}`,
	`src/routes/+page.svelte:11 ${plain}`,
	'src/routes/+page.svelte:13 no <style> in pages',
	`src/routes/args/+page.svelte:4 ${script}`,
	`src/routes/args/+page.svelte:5 ${script}`,
	...['commented', 'quoted', 'extra', 'css', 'only-error'].map(
		(c) => `src/routes/args/+page.svelte:8 ${undefinedClass(c)}`
	),
	`src/routes/other/+page.svelte:3 ${script}`,
	`src/routes/other/+page.svelte:4 ${script}`,
	`src/routes/other/+page.svelte:6 ${plain}`,
	`src/routes/other/+page.svelte:7 ${snippet}`,
	`src/routes/other/+page.svelte:8 ${snippet}`,
	`src/routes/other/Panel.svelte:2 ${script}`,
	`src/routes/other/Panel.svelte:3 ${script}`,
	`src/routes/other/Panel.svelte:3 ${copy("'closeLabel'")}`,
	`src/routes/other/Panel.svelte:5 ${copy("'Hochladen'")}`,
	`src/routes/other/Panel.svelte:5 ${copy('aria-label')}`,
	`src/routes/other/Panel.svelte:6 ${copy("'★'")}`,
	'src/routes/typed/+page.svelte:5 reads data without a +page.ts load next to it',
	'src/routes/views.ts:6 getter called in the constructor; store it and read it in $derived',
	'src/routes/views.ts:7 keyed context; use createContext()',
	'src/routes/views.ts:9 view created inside a function; create views at component init',
	'src/styles/app.css:4 colour literal; use a theme.css token',
	...['!shadow-sm', 'md:bg-red-500', 'text-[13px]'].map(
		(u) => `src/styles/app.css:5 utility "${u}" sets a colour, radius, shadow, blur or font size`
	),
	'src/styles/app.css:6 box-shadow belongs to theme.css',
	'src/styles/app.css:6 unscoped [data-slot] restyle; put it in the overrides layer of theme.css',
	'src/styles/app.css:8 font-size belongs to theme.css',
	'src/styles/app.css:8 no blur or drop shadow',
	'src/styles/app.css:10 styles belong inside @layer layout',
	'src/styles/error.css:1 colour #123456 is not a theme.css token value',
	'src/styles/unused.css is not imported by src/app.css',
	'src/routes/typed/+page.svelte:1 no <script module> in pages',
	`src/routes/typed/+page.svelte:11 ${script}`,
	'src/routes/typed/+page.svelte:14 no HtmlTag in pages; prepare values in the view',
	'src/routes/typed/+page.svelte:15 no ConstTag in pages; prepare values in the view',
	'src/routes/typed/+page.svelte:15 no DebugTag in pages; prepare values in the view',
	'src/routes/typed/+page.svelte:16 no style attribute; use style:--prop',
	`src/routes/typed/+page.svelte:16 ${snippet}`,
	'src/routes/typed/+page.svelte:16 style: only for custom properties',
	`src/routes/typed/+page.svelte:17 ${undefinedClass('missing')}`,
	'src/routes/typed/+page.svelte:17 render without arguments'
].sort((a, b) => a.localeCompare(b, 'en', { numeric: true }));

const repo = new URL('..', import.meta.url).pathname;
let fixture = '';

beforeAll(() => {
	fixture = mkdtempSync(join(tmpdir(), 'check-pages-'));
	for (const [path, lines] of Object.entries(tree)) {
		mkdirSync(dirname(join(fixture, path)), { recursive: true });
		writeFileSync(join(fixture, path), lines.join('\n') + '\n');
	}
});
afterAll(() => rmSync(fixture, { recursive: true, force: true }));

test('reports every violation in the fixture tree', async () => {
	expect(await checkProject(fixture)).toEqual(expected);
});

test('the CLI takes a root and exits 1 on violations', () => {
	const run = Bun.spawnSync(['bun', 'scripts/check-pages.ts', fixture], { cwd: repo });
	expect(run.exitCode).toBe(1);
	expect(run.stderr.toString()).toContain(`${expected.length} contract violation(s)`);
});
