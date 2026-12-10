/**
 * Enforces the three-layer rule: page files (+page/+layout/+error.svelte) hold the UI copy,
 * route-folder .ts / .svelte.ts files hold that page's logic and data, src/lib holds only
 * generic modules. Svelte, TypeScript and CSS are read as ASTs.
 *
 * Page contract, on every app .svelte file outside src/lib/components/ui/
 * (page files, route-folder components and generic src/lib components):
 * - script: imports, `$props()` (literal defaults only) and at most one `new View(...)`,
 *   where `View` is a value import from the same folder (`./…`) or from src/lib
 *   (`#lib/…`, `$lib/…`) and every argument is a prop getter: a parameterless arrow
 *   returning a `$props()` name or a plain member of it (`new DashboardView(() => data)`);
 *   no <script module>
 * - a page or layout that reads the `data` prop has a load file next to it
 * - markup: values are plain references (`view.x`, `item.y`) or literals (numbers may be
 *   negative), no other expressions; also for spreads, {#each} keys, {#await}/{#key},
 *   directives and {@attach}
 * - attribute values may mix static text with plain references
 *   (`aria-label="{row.name} neu starten"`); every reference is checked as above
 * - no {@html}, {@const}, {@debug}
 * - class attributes are static text (toggle with class:name={view.flag}); every class
 *   name, also in class: directives, is a selector class of a stylesheet that src/app.css
 *   imports (error.css excluded, it styles error.html)
 * - no <style>, no `style=`, only `style:--custom-property`
 * - snippet parameters are names or `{ a, b }` destructurings: no types, defaults or
 *   computed keys
 *
 * No UI copy outside page files: route-folder components and all of src/lib
 * (components/ui included):
 * - .svelte markup: no text containing letters, digits or symbols, no string literal in
 *   `{…}`, no literal text in copy attributes (aria-label, title, placeholder, alt,
 *   label, …) or copy-named props (`closeLabel="Close"`, `description="…"`)
 * - src/lib .ts/.js and every non-page .svelte script: no such string assigned to, or used
 *   as default for, a property, field or variable named label/title/description/
 *   placeholder/ariaLabel/text/alt/closeLabel (or ending in one of them, e.g.
 *   `mobileTitle`), also through a `const` holding the string
 * Route-folder .ts files are not checked for copy: data and copy look the same there.
 *
 * Lib boundary, on every .ts/.js/.svelte file under src/lib (components/ui included):
 * - no import, re-export (`export … from`, `export * from`), dynamic `import()`,
 *   `import x = require()` or `import('…')` type resolving into src/routes (relative,
 *   `#lib/..`, `$lib/..`, package.json `imports` aliases, absolute paths)
 * - dynamic `import()` takes a literal specifier
 *
 * Views, on every script outside src/lib/components/ui:
 * - no `setContext`/`getContext`/`hasContext` (keyed contexts); use `createContext()`
 * - a constructor stores its getter arguments and never calls them (that reads load data once)
 * - no `new …View()` inside a function: views are created at component init
 *
 * Stylesheets imported by src/app.css, except theme.css (the token source):
 * - every rule inside `@layer layout`; a `[data-slot]` selector names a feature class too
 *   (app-wide shadcn restyles live in the overrides layer of theme.css)
 * - no colour literals (hex, rgb(), oklch(), …), no Tailwind palette colours, no
 *   font-size/font-family/font/border-radius/box-shadow/text-shadow declarations other
 *   than `none`/`0`, no blur() or drop-shadow() filters, no arbitrary `text-[…]`/`font-[…]` and no
 *   rounded/shadow/blur utilities in `@apply`. Geometry (spacing, widths, grid tracks) is free.
 * - src/styles/error.css (fallback without the framework) uses only colour values that
 *   theme.css defines as tokens
 *
 * Usage: bun scripts/check-pages.ts [root]  (root defaults to the repo; exit 1 on violations)
 */
import { tsPlugin } from '@sveltejs/acorn-typescript';
import { Parser } from 'acorn';
import { Glob } from 'bun';
import { dirname, isAbsolute, normalize, relative, resolve } from 'node:path';
import { parse } from 'svelte/compiler';

type Node = { type: string; start: number; [key: string]: unknown };

const TsParser = Parser.extend(tsPlugin());

const copyAttributes = new Set([
	'aria-label',
	'aria-description',
	'aria-roledescription',
	'aria-placeholder',
	'aria-valuetext',
	'title',
	'placeholder',
	'alt',
	'label'
]);
const copyNames = /^(label|title|description|placeholder|ariaLabel|text|alt|closeLabel)$/;
const copySuffix = /[a-z0-9](Label|Title|Description|Placeholder|Text|Alt)$/;
const isCopyName = (name: unknown) =>
	typeof name === 'string' &&
	(copyNames.test(name) || copySuffix.test(name) || name === 'aria-label');
/** Letters, digits or symbols (★, →): visible words or signs, not whitespace or punctuation. */
const hasText = (s: unknown) => typeof s === 'string' && /[\p{L}\p{N}\p{S}]/u.test(s);
/** The only files that may carry UI copy. */
const isPageFile = (file: string) => /(^|\/)\+(page|layout|error)(@[^/]*)?\.svelte$/.test(file);
const isUiKit = (file: string) => file.startsWith('src/lib/components/ui/');

/** Name of an identifier, a string literal key or a non-computed member property. */
function nameOf(n: Node | null | undefined): string | undefined {
	if (!n) return undefined;
	if (n.type === 'Identifier' || n.type === 'PrivateIdentifier') return n.name as string;
	if (n.type === 'Literal' && typeof n.value === 'string') return n.value;
	if (n.type === 'MemberExpression' && !n.computed) return nameOf(n.property as Node);
	return undefined;
}

/**
 * A string with text, also behind `as`, `!`, ternaries, `??`/`||`, `+` and names of
 * `const`s in `strings` (names bound to such a string in the same script).
 */
function copyString(e: Node | null | undefined, strings: Set<string>): boolean {
	if (!e) return false;
	const is = (n: unknown) => copyString(n as Node, strings);
	switch (e.type) {
		case 'Literal':
			return hasText(e.value);
		case 'Identifier':
			return strings.has(e.name as string);
		case 'TemplateLiteral':
			return (
				(e.quasis as Node[]).some((q) => hasText((q.value as { cooked: string }).cooked)) ||
				(e.expressions as Node[]).some(is)
			);
		case 'ConditionalExpression':
			return is(e.consequent) || is(e.alternate);
		case 'LogicalExpression':
			return is(e.left) || is(e.right);
		case 'BinaryExpression':
			return e.operator === '+' && (is(e.left) || is(e.right));
		case 'TSAsExpression':
		case 'TSSatisfiesExpression':
		case 'TSNonNullExpression':
		case 'ParenthesizedExpression':
			return is(e.expression);
	}
	return false;
}

/** Visits every node of an ESTree or Svelte AST. */
function walk(node: unknown, visit: (n: Node) => boolean | void) {
	if (!node || typeof node !== 'object') return;
	if (Array.isArray(node)) {
		for (const c of node) walk(c, visit);
		return;
	}
	const n = node as Node;
	if (typeof n.type !== 'string') return;
	if (visit(n) === false) return;
	for (const [key, child] of Object.entries(n)) {
		if (key === 'metadata' || key === 'loc' || key === 'parent') continue;
		if (child && typeof child === 'object') walk(child, visit);
	}
}

const isFunction = (n: Node) =>
	['ArrowFunctionExpression', 'FunctionExpression', 'FunctionDeclaration'].includes(n.type);

/** `const` names bound to a string with text, transitively (`const a = 'x'; const b = a;`). */
function copyConsts(programs: unknown[]): Set<string> {
	const strings = new Set<string>();
	const decls: [string, Node][] = [];
	walk(programs, (n) => {
		if (n.type === 'VariableDeclaration' && n.kind === 'const') {
			for (const d of n.declarations as Node[]) {
				const name = nameOf(d.id as Node);
				if (name && d.init) decls.push([name, d.init as Node]);
			}
		}
	});
	for (let grew = true; grew;) {
		grew = false;
		for (const [name, init] of decls) {
			if (strings.has(name) || !copyString(init, strings)) continue;
			strings.add(name);
			grew = true;
		}
	}
	return strings;
}

/** Tailwind utilities that set colours, radii, shadows, blur or free font sizes. */
const forbiddenUtility =
	/^(text-\[|font-\[|rounded|shadow-(?!none$)|shadow$|inset-shadow|text-shadow|drop-shadow|blur|backdrop-blur)|^(bg|text|border(-[trblxyse])?|outline|ring|fill|stroke|from|via|to|decoration|accent|caret|divide|placeholder|shadow)-(red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|slate|gray|zinc|neutral|stone|black|white)\b/;
const colourLiteral = /#[0-9a-f]{3,8}\b|\b(rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(/i;
const tokenProperty =
	/^(font-size|font-family|font|border(-[a-z]+)*-radius|box-shadow|text-shadow)$/;

export async function checkProject(root: string): Promise<string[]> {
	root = resolve(root);
	const errors: string[] = [];
	const read = (file: string) => Bun.file(`${root}/${file}`).text();
	const scan = (pattern: string) => Array.fromAsync(new Glob(pattern).scan(root));
	const lineOf = (source: string, offset: number) => source.slice(0, offset).split('\n').length;

	// ---- stylesheets --------------------------------------------------------------------

	/** Selector classes of the stylesheets src/app.css imports (relative `@import`s, transitively). */
	const classes = new Set<string>();
	const parseCss = (css: string) => parse(`<style>${css}</style>`, { modern: true }).css!;
	const cssOffset = '<style>'.length;
	const themeColours = new Set<string>();
	const imported = new Set<string>();
	const queue = ['src/app.css'];
	while (queue.length) {
		const file = queue.shift()!;
		if (imported.has(file) || !(await Bun.file(`${root}/${file}`).exists())) continue;
		imported.add(file);
		const source = await read(file);
		const sheet = parseCss(source);
		const fail = (node: Node, rule: string) =>
			errors.push(`${file}:${lineOf(source, node.start - cssOffset)} ${rule}`);
		const theme = file === 'src/styles/theme.css';
		for (const top of sheet.children as unknown as Node[]) {
			if (top.type === 'Atrule' && top.name === 'import') {
				const spec = String(top.prelude).match(/^['"](\.[^'"]+)['"]/)?.[1];
				if (spec) queue.push(normalize(`${dirname(file)}/${spec}`));
			} else if (
				!theme &&
				!(top.type === 'Atrule' && top.name === 'layer' && top.prelude === 'layout')
			) {
				fail(top, 'styles belong inside @layer layout');
			}
		}
		walk(sheet, (n) => {
			if (n.type === 'ClassSelector') classes.add(n.name as string);
			if (theme) {
				if (n.type === 'Declaration' && String(n.property).startsWith('--'))
					for (const [hex] of String(n.value).matchAll(/#[0-9a-f]{3,8}\b/gi))
						themeColours.add(hex.toLowerCase());
				return;
			}
			// A data-slot selector without a feature class restyles that component app-wide.
			if (n.type === 'Rule') {
				for (const selector of (n.prelude as Node).children as Node[]) {
					let slot = false;
					let scoped = false;
					walk(selector, (m) => {
						if (m.type === 'AttributeSelector' && m.name === 'data-slot') slot = true;
						if (m.type === 'ClassSelector' || m.type === 'NestingSelector') scoped = true;
					});
					if (slot && !scoped)
						fail(n, 'unscoped [data-slot] restyle; put it in the overrides layer of theme.css');
				}
			}
			if (n.type === 'Declaration') {
				const value = String(n.value);
				if (colourLiteral.test(value)) fail(n, 'colour literal; use a theme.css token');
				if (tokenProperty.test(String(n.property)) && !/^(none|0)$/.test(value.trim()))
					fail(n, `${String(n.property)} belongs to theme.css`);
				if (/filter$/.test(String(n.property)) && /blur|drop-shadow/.test(value))
					fail(n, 'no blur or drop shadow');
			} else if (n.type === 'Atrule' && n.name === 'apply') {
				const prelude = String(n.prelude);
				if (colourLiteral.test(prelude)) fail(n, 'colour literal; use a theme.css token');
				for (const u of prelude.split(/\s+/).filter(Boolean)) {
					const utility = u.slice(u.lastIndexOf(':') + 1).replace(/^[!-]+/, '');
					if (forbiddenUtility.test(utility))
						fail(n, `utility "${u}" sets a colour, radius, shadow, blur or font size`);
				}
			}
		});
	}
	for (const file of await scan('src/styles/*.css')) {
		if (file !== 'src/styles/error.css' && !imported.has(file))
			errors.push(`${file} is not imported by src/app.css`);
	}
	const errorCss = 'src/styles/error.css';
	if (await Bun.file(`${root}/${errorCss}`).exists()) {
		const source = await read(errorCss);
		walk(parseCss(source), (n) => {
			if (n.type !== 'Declaration') return;
			for (const [hex] of String(n.value).matchAll(/#[0-9a-f]{3,8}\b/gi)) {
				if (!themeColours.has(hex.toLowerCase()))
					errors.push(
						`${errorCss}:${lineOf(source, n.start - cssOffset)} colour ${hex} is not a theme.css token value`
					);
			}
		});
	}

	// ---- module resolution --------------------------------------------------------------

	/** package.json `imports` (`#lib/*` → `./src/lib/*`) plus SvelteKit's `$lib`. */
	const aliases: [string, string][] = [
		['$lib', './src/lib'],
		['$lib/*', './src/lib/*']
	];
	const pkg = Bun.file(`${root}/package.json`);
	if (await pkg.exists()) {
		const imports = ((await pkg.json()).imports ?? {}) as Record<string, unknown>;
		for (const [k, v] of Object.entries(imports)) {
			if (typeof v === 'string') aliases.push([k, v]);
		}
	}

	/** Repo-relative target of a specifier, or null for packages. */
	const resolveSpecifier = (file: string, spec: string): string | null => {
		if (spec.startsWith('file://')) spec = new URL(spec).pathname;
		if (spec.startsWith('.')) return normalize(`${dirname(file)}/${spec}`);
		if (isAbsolute(spec)) return relative(root, spec);
		for (const [key, target] of aliases) {
			if (key.endsWith('*') && spec.startsWith(key.slice(0, -1)))
				return normalize(target.replace('*', spec.slice(key.length - 1)));
			if (spec === key) return normalize(target);
		}
		return null;
	};

	const routeFiles = new Set(await scan('src/routes/**/*'));

	// ---- page contract ----------------------------------------------------------------

	const isReference = (e: Node): boolean =>
		e.type === 'Identifier' ||
		(e.type === 'MemberExpression' && !e.computed && isReference(e.object as Node));
	/** `$props()` targets: a name or a destructuring whose defaults are literals. */
	const plainProps = (id: Node): boolean =>
		id.type === 'Identifier' ||
		(id.type === 'ObjectPattern' &&
			(id.properties as Node[]).every((p) => {
				if (p.type === 'RestElement') return (p.argument as Node).type === 'Identifier';
				const v = p.value as Node;
				return (
					!p.computed &&
					(v.type === 'Identifier' ||
						(v.type === 'AssignmentPattern' &&
							(v.left as Node).type === 'Identifier' &&
							(v.right as Node).type === 'Literal'))
				);
			}));
	const isPropsCall = (init: Node | null): boolean =>
		init?.type === 'CallExpression' &&
		(init.callee as Node).type === 'Identifier' &&
		(init.callee as Node).name === '$props' &&
		(init.arguments as Node[]).length === 0;
	/** References and literals; the only operator is `-` on a number (`tabindex={-1}`). */
	const isValue = (e: Node): boolean =>
		isReference(e) ||
		e.type === 'Literal' ||
		(e.type === 'UnaryExpression' &&
			e.operator === '-' &&
			typeof (e.argument as Node).value === 'number');
	/** Snippet parameter: a name or `{ a, b }`, nothing computed, typed or defaulted. */
	const plainParam = (p: Node): boolean =>
		!p.typeAnnotation &&
		(p.type === 'Identifier' ||
			(p.type === 'ObjectPattern' &&
				(p.properties as Node[]).every(
					(q) => q.type === 'Property' && !q.computed && (q.value as Node).type === 'Identifier'
				)));
	const viewSource = (spec: string) => /^(\.\/(?!.*\.\.\/)|#lib\/|\$lib\/)/.test(spec);

	function checkPage(file: string, source: string, ast: ReturnType<typeof parse>) {
		const fail = (node: Node, rule: string) =>
			errors.push(`${file}:${lineOf(source, node.start)} ${rule}`);

		if (ast.css) fail(ast.css as unknown as Node, 'no <style> in pages');
		if (ast.module) fail(ast.module as unknown as Node, 'no <script module> in pages');
		const body = (ast.instance?.content.body ?? []) as Node[];
		/** Value imports from the route folder or src/lib: the possible view classes. */
		const views = new Set<string>();
		for (const stmt of body) {
			if (stmt.type !== 'ImportDeclaration' || stmt.importKind === 'type') continue;
			if (!viewSource(String((stmt.source as Node).value))) continue;
			for (const s of stmt.specifiers as Node[]) {
				if (s.importKind !== 'type') views.add(nameOf(s.local as Node) ?? '');
			}
		}
		/** Names bound by `$props()`: the whole object or its destructured props. */
		const props = new Set<string>();
		for (const stmt of body) {
			for (const d of stmt.type === 'VariableDeclaration' ? (stmt.declarations as Node[]) : []) {
				if (!isPropsCall(d.init as Node | null)) continue;
				const id = d.id as Node;
				if (id.type === 'Identifier') props.add(id.name as string);
				for (const p of id.type === 'ObjectPattern' ? (id.properties as Node[]) : []) {
					const v = (p.type === 'RestElement' ? p.argument : p.value) as Node;
					const local = v.type === 'AssignmentPattern' ? (v.left as Node) : v;
					if (local.type === 'Identifier') props.add(local.name as string);
				}
			}
		}
		const load = file.match(/\+(page|layout)(@[^/]*)?\.svelte$/)?.[1];
		if (load && props.has('data')) {
			const dir = dirname(file);
			if (
				!['.ts', '.js', '.server.ts', '.server.js'].some((x) =>
					routeFiles.has(`${dir}/+${load}${x}`)
				)
			)
				fail(ast.instance as unknown as Node, `reads data without a +${load}.ts load next to it`);
		}
		/** `() => data` or `() => data.items`: the view reads the prop lazily, so it stays reactive. */
		const propGetter = (a: Node) => {
			if (a.type !== 'ArrowFunctionExpression' || (a.params as Node[]).length || a.async)
				return false;
			let e = a.body as Node;
			while (e.type === 'MemberExpression' && !e.computed) e = e.object as Node;
			return isReference(a.body as Node) && e.type === 'Identifier' && props.has(e.name as string);
		};
		let count = 0;
		for (const stmt of body) {
			if (stmt.type === 'ImportDeclaration') continue;
			const decls = stmt.type === 'VariableDeclaration' ? (stmt.declarations as Node[]) : null;
			const ok = decls?.every((d) => {
				const init = d.init as Node | null;
				if (!init) return false;
				if (init.type === 'NewExpression') {
					const callee = init.callee as Node;
					return (
						callee.type === 'Identifier' &&
						views.has(callee.name as string) &&
						(init.arguments as Node[]).every(propGetter) &&
						++count === 1
					);
				}
				return isPropsCall(init) && plainProps(d.id as Node);
			});
			if (!ok)
				fail(
					stmt,
					'script may only import, read $props() or create one view imported from ./ or #lib (new View(() => prop))'
				);
		}

		const expr = (node: Node, e: Node | null | undefined, what: string) => {
			if (e && !isValue(e)) fail(node, `${what} must be a plain reference, prepare it in the view`);
		};

		const visit = (node: Node | null | undefined) => {
			if (!node || typeof node !== 'object') return;
			switch (node.type) {
				case 'ExpressionTag':
					expr(node, node.expression as Node, 'expression');
					break;
				case 'RenderTag': {
					let call = node.expression as Node;
					if (call.type === 'ChainExpression') call = call.expression as Node;
					if (call.type !== 'CallExpression' || (call.arguments as Node[]).length)
						fail(node, 'render without arguments');
					else expr(node, call.callee as Node, '{@render} target');
					break;
				}
				case 'IfBlock':
					expr(node, node.test as Node, '{#if} test');
					break;
				case 'EachBlock':
					expr(node, node.expression as Node, '{#each} list');
					expr(node, node.key as Node | null, '{#each} key');
					break;
				case 'AwaitBlock':
				case 'KeyBlock':
				case 'AttachTag':
				case 'SpreadAttribute':
					expr(node, node.expression as Node, node.type);
					break;
				case 'HtmlTag':
				case 'ConstTag':
				case 'DebugTag':
					fail(node, `no ${node.type} in pages; prepare values in the view`);
					break;
				case 'SnippetBlock':
					if (!(node.parameters as Node[]).every(plainParam))
						fail(node, 'snippet parameters are plain names or { a, b }');
					break;
				case 'Attribute': {
					const value = node.value;
					if (node.name === 'style') fail(node, 'no style attribute; use style:--prop');
					if (node.name === 'class' && !Array.isArray(value) && value !== true)
						fail(node, 'class must be static text; use class:name={view.flag}');
					if (Array.isArray(value) && node.name === 'class') {
						const parts = value as Node[];
						if (parts.some((p) => p.type !== 'Text'))
							fail(node, 'class must be static text; use class:name={view.flag}');
						for (const p of parts) {
							if (p.type !== 'Text') continue;
							for (const c of String(p.data).split(/\s+/).filter(Boolean)) {
								if (!classes.has(c)) fail(node, `class "${c}" is not defined in src/styles`);
							}
						}
					}
					break;
				}
				case 'StyleDirective':
					if (!String(node.name).startsWith('--')) fail(node, 'style: only for custom properties');
					break;
				case 'ClassDirective':
					if (!classes.has(String(node.name)))
						fail(node, `class "${node.name}" is not defined in src/styles`);
					expr(node, node.expression as Node, node.type);
					break;
				case 'BindDirective':
				case 'OnDirective':
				case 'UseDirective':
				case 'TransitionDirective':
				case 'AnimateDirective':
					expr(node, node.expression as Node, node.type);
					break;
			}
			for (const [key, child] of Object.entries(node)) {
				if (['expression', 'test', 'key', 'metadata', 'parameters'].includes(key)) continue;
				if (Array.isArray(child)) child.forEach((c) => visit(c as Node));
				else if (child && typeof child === 'object' && 'type' in child) visit(child as Node);
			}
		};
		visit(ast.fragment as unknown as Node);
	}

	// ---- scripts: lib boundary, copy, views ---------------------------------------------

	const copyRule = (what: string) =>
		`no UI copy outside page files (${what}); take it as a prop from the page`;

	/** Lib boundary and copy assignments in one script (ESTree program). */
	function checkLibScript(
		file: string,
		source: string,
		program: unknown,
		strings: Set<string>,
		offset = 0
	) {
		const fail = (node: Node, rule: string) =>
			errors.push(`${file}:${lineOf(source, node.start + offset)} ${rule}`);
		const boundary = (node: Node, source: Node | null | undefined) => {
			if (!source || !file.startsWith('src/lib/')) return;
			let spec: string | undefined;
			if (source.type === 'Literal' && typeof source.value === 'string') spec = source.value;
			else if (source.type === 'TemplateLiteral' && !(source.expressions as Node[]).length)
				spec = (source.quasis as Node[])
					.map((q) => (q.value as { cooked: string }).cooked)
					.join('');
			if (spec === undefined) {
				fail(node, 'dynamic import() in src/lib needs a literal specifier');
				return;
			}
			const target = resolveSpecifier(file, spec);
			if (
				/(^|[/\\])src[/\\]routes([/\\]|$)/.test(spec) ||
				(target !== null && /^src[/\\]routes([/\\]|$)/.test(target))
			)
				fail(node, `src/lib must not import from src/routes ('${spec}')`);
		};
		const copy = (node: Node, name: unknown, value: Node | null | undefined) => {
			if (isCopyName(name) && copyString(value, strings)) fail(node, copyRule(`'${String(name)}'`));
		};

		walk(program, (n) => {
			switch (n.type) {
				case 'ImportDeclaration':
				case 'ExportNamedDeclaration':
				case 'ExportAllDeclaration':
					boundary(n, n.source as Node | null);
					break;
				case 'ImportExpression':
					boundary(n, n.source as Node);
					break;
				case 'TSImportType':
					boundary(
						n,
						(n.argument as Node)?.type === 'TSLiteralType'
							? ((n.argument as Node).literal as Node)
							: (n.argument as Node)
					);
					break;
				case 'TSExternalModuleReference':
					boundary(n, n.expression as Node);
					break;
				case 'Property':
					if ((n.value as Node)?.type === 'AssignmentPattern')
						copy(n, nameOf(n.key as Node), (n.value as Node).right as Node);
					else if (!n.computed) copy(n, nameOf(n.key as Node), n.value as Node);
					break;
				case 'PropertyDefinition':
				case 'ClassProperty':
					if (!n.computed) copy(n, nameOf(n.key as Node), n.value as Node);
					break;
				case 'AssignmentPattern':
					copy(n, nameOf(n.left as Node), n.right as Node);
					break;
				case 'AssignmentExpression':
					copy(n, nameOf(n.left as Node), n.right as Node);
					break;
				case 'VariableDeclarator':
					copy(n, nameOf(n.id as Node), n.init as Node);
					break;
			}
		});
	}

	/** Keyed contexts, getters read in a constructor, views created inside functions. */
	function checkViews(file: string, source: string, program: unknown, offset = 0) {
		const fail = (node: Node, rule: string) =>
			errors.push(`${file}:${lineOf(source, node.start + offset)} ${rule}`);
		const visit = (node: unknown, inFunction: boolean) =>
			walk(node, (n) => {
				if (
					n.type === 'CallExpression' &&
					(n.callee as Node).type === 'Identifier' &&
					/^(set|get|has)Context$/.test(nameOf(n.callee as Node) ?? '')
				)
					fail(n, 'keyed context; use createContext()');
				if (
					n.type === 'NewExpression' &&
					inFunction &&
					/View$/.test(nameOf(n.callee as Node) ?? '')
				)
					fail(n, 'view created inside a function; create views at component init');
				if (n.type === 'MethodDefinition' && n.kind === 'constructor') {
					const fn = n.value as Node;
					const params = new Set((fn.params as Node[]).map((p) => nameOf(p)).filter(Boolean));
					walk(fn.body, (m) => {
						if (isFunction(m)) return false;
						const callee = m.callee as Node | undefined;
						if (
							m.type === 'CallExpression' &&
							callee?.type === 'Identifier' &&
							params.has(nameOf(callee))
						)
							fail(m, 'getter called in the constructor; store it and read it in $derived');
					});
					visit(fn.body, false);
					return false;
				}
				if (isFunction(n)) {
					visit(n.params, true);
					visit(n.body, true);
					return false;
				}
			});
		visit(program, false);
	}

	/** Copy in the markup of a non-page component. */
	function checkCopyMarkup(file: string, source: string, fragment: unknown, strings: Set<string>) {
		const fail = (node: Node, rule: string) =>
			errors.push(`${file}:${lineOf(source, node.start)} ${rule}`);
		walk(fragment, (n) => {
			if (n.type === 'Text' && hasText(n.data)) {
				fail(n, copyRule(`'${String(n.data).trim()}'`));
			} else if (n.type === 'ExpressionTag' && copyString(n.expression as Node, strings)) {
				fail(n, copyRule('string in markup'));
			} else if (n.type === 'Attribute') {
				if (copyAttributes.has(String(n.name).toLowerCase()) || isCopyName(n.name)) {
					const parts = (Array.isArray(n.value) ? n.value : [n.value]) as Node[];
					const literal = parts.some(
						(p) =>
							p &&
							typeof p === 'object' &&
							((p.type === 'Text' && hasText(p.data)) ||
								(p.type === 'ExpressionTag' && copyString(p.expression as Node, strings)))
					);
					if (literal) fail(n, copyRule(String(n.name)));
				}
				return false; // attribute text is not markup text; expressions are covered by scripts
			}
		});
	}

	for (const file of await scan('src/**/*.svelte')) {
		const source = await read(file);
		const ast = parse(source, { modern: true });
		const scripts = [ast.module, ast.instance].filter((s) => s != null);
		if (!isUiKit(file)) {
			checkPage(file, source, ast);
			for (const script of scripts) checkViews(file, source, script.content);
		}
		if (!isPageFile(file)) {
			const strings = copyConsts(scripts.map((s) => s.content));
			for (const script of scripts) checkLibScript(file, source, script.content, strings);
			checkCopyMarkup(file, source, ast.fragment, strings);
		}
	}

	for (const file of await scan('src/{lib,routes}/**/*.{ts,js,mts,mjs}')) {
		if (file.endsWith('.d.ts')) continue;
		const source = await read(file);
		let program: unknown;
		try {
			program = TsParser.parse(source, { ecmaVersion: 'latest', sourceType: 'module' });
		} catch (e) {
			errors.push(`${file} cannot be parsed: ${(e as Error).message}`);
			continue;
		}
		if (file.startsWith('src/lib/')) checkLibScript(file, source, program, copyConsts([program]));
		if (!isUiKit(file)) checkViews(file, source, program);
	}

	return [...new Set(errors)].sort((a, b) => a.localeCompare(b, 'en', { numeric: true }));
}

if (import.meta.main) {
	const root = process.argv[2] ?? new URL('..', import.meta.url).pathname;
	const errors = await checkProject(root);
	if (errors.length) {
		console.error(errors.join('\n'));
		console.error(`\n${errors.length} contract violation(s)`);
		process.exit(1);
	}
	console.log('page contract, copy, lib boundary, views and stylesheets: ok');
}
