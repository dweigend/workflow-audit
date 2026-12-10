/**
 * Shared UI contract test. Copy verbatim into every project; only edit `routes` and `overlays`.
 * Asserts on the rendered page, on desktop and phone: dark colour scheme, four font sizes
 * and JetBrains Mono only (text and every form control, also without text), square corners
 * (SVG bars included), no visible box or text shadow, blur filter or backdrop filter (elements
 * and their ::before/::after), no sideways scrolling on phones and no moderate, serious or
 * critical Axe violations. Colour sources are not measured here: check-pages.ts allows colours
 * only from theme.css tokens.
 */
import AxeBuilder from '@axe-core/playwright';
import { expect, test, type Page } from '@playwright/test';

const routes = ['/', '/context', '/worktrees', '/files', '/compare', '/graph'];

/** Open states to check too: route → one function per state (dialog, select, menu, popover,
 *  empty state); each starts from a freshly loaded page. */
const overlays: Record<string, ((page: Page) => Promise<void>)[]> = {
	'/': [
		async (page) => {
			await page.getByRole('combobox', { name: 'Projekt' }).click();
			await expect(page.getByRole('listbox')).toBeVisible();
		},
		async (page) => {
			await page.getByRole('link', { name: 'Flythrough öffnen' }).first().click();
			await expect(page.getByRole('heading', { name: 'Flythrough' })).toBeVisible();
		},
		async (page) => {
			await page.getByRole('link', { name: 'Flythrough öffnen' }).first().click();
			await page.getByRole('button', { name: 'Diff' }).first().click();
			await expect(page.locator('pre')).toBeVisible();
		},
		async (page) => {
			await page.goto('/?project=unbekannt');
			await expect(page.locator('h1')).toBeVisible();
		}
	],
	'/context': [(page) => page.goto('/context?project=unbekannt')],
	'/worktrees': [(page) => page.goto('/worktrees?project=unbekannt')],
	'/files': [(page) => page.goto('/files?project=unbekannt')],
	'/compare': [(page) => page.goto('/compare?project=unbekannt')],
	'/graph': [(page) => page.goto('/graph?project=unbekannt')]
};

const viewports = [
	{ name: 'desktop', width: 1440, height: 900 },
	{ name: 'phone', width: 390, height: 844 }
];

async function expectContract(page: Page) {
	await page.evaluate(() => document.fonts.ready);
	// Measure settled overlays, not their fade or zoom (finite animations only).
	await page.evaluate(() =>
		Promise.all(
			document
				.getAnimations()
				.filter((a) => a.effect?.getComputedTiming().endTime !== Infinity)
				.map((a) => a.finished.catch(() => {}))
		)
	);
	const rendered = await page.evaluate(() => {
		const sizes = new Set<string>();
		const families = new Set<string>();
		const rounded: string[] = [];
		const haze: string[] = [];
		// Tailwind's ring stack leaves zero-length shadows; only a non-zero length shows.
		const visible = (shadow: string) => /[1-9]/.test(shadow.replace(/rgba?\([^)]*\)/g, ''));
		const hazy = (s: CSSStyleDeclaration) =>
			visible(s.boxShadow) ||
			visible(s.textShadow) ||
			/(blur|drop-shadow)\([^)]*[1-9]/.test(s.filter) ||
			!['none', ''].includes(s.backdropFilter);
		const control = 'input, textarea, select, button';
		for (const el of document.querySelectorAll('body *')) {
			const style = getComputedStyle(el);
			if ((el.textContent?.trim() || el.matches(control)) && style.display !== 'none') {
				sizes.add(style.fontSize);
				families.add(style.fontFamily.split(',')[0].replaceAll('"', '').trim());
			}
			if (style.borderRadius !== '0px') rounded.push(el.tagName);
			const pseudo = ['::before', '::after'].some((p) => {
				const s = getComputedStyle(el, p);
				return s.content !== 'none' && (hazy(s) || s.borderRadius !== '0px');
			});
			if (el.checkVisibility() && (hazy(style) || pseudo))
				haze.push(`${el.tagName}[data-slot=${el.getAttribute('data-slot')}]`);
			const d = el.getAttribute('d') ?? '';
			if (el instanceof SVGPathElement && /[aA]/.test(d) && el.closest('.lc-bars'))
				rounded.push('svg-bar');
		}
		const overflow = document.documentElement.scrollWidth - window.innerWidth;
		const scheme = getComputedStyle(document.documentElement).colorScheme;
		return { sizes: [...sizes].sort(), families: [...families], rounded, haze, overflow, scheme };
	});
	expect(rendered.scheme).toBe('dark');
	expect(rendered.sizes.filter((s) => !['12px', '14px', '16px', '24px'].includes(s))).toEqual([]);
	expect(rendered.families).toEqual(['JetBrains Mono Variable']);
	expect(rendered.rounded).toEqual([]);
	expect(rendered.haze).toEqual([]);
	expect(rendered.overflow).toBeLessThanOrEqual(0);

	// Axe's default regions (dialogs, svg) plus popups portaled to <body> (listbox, menu,
	// tooltip): they belong to the control that owns them, not to a landmark.
	const regionMatcher =
		'dialog, [role=dialog], [role=alertdialog], svg, [role=listbox], [role=menu], [role=tooltip]';
	const axe = await new AxeBuilder({ page })
		.options({ checks: { region: { options: { regionMatcher } } } })
		.analyze();
	const relevant = axe.violations.filter((v) => v.impact !== 'minor');
	expect(relevant.map((v) => `${v.id}: ${v.nodes.length}`)).toEqual([]);
}

for (const viewport of viewports) {
	for (const route of routes) {
		test(`${route} keeps the UI contract (${viewport.name})`, async ({ page }) => {
			await page.setViewportSize(viewport);
			await page.goto(route);
			await expect(page.locator('h1')).toBeVisible();
			await expectContract(page);
			for (const open of overlays[route] ?? []) {
				await page.goto(route);
				await expect(page.locator('h1')).toBeVisible();
				await open(page);
				await expectContract(page);
			}
		});
	}
}

test('phone menu is a keyboard dialog with 48 px targets, closes by button, Escape, navigation and desktop', async ({
	page
}) => {
	await page.setViewportSize(viewports[1]);
	await page.goto(routes[0]);
	// Phones use the layout's bottom drawer, titled "Menü" in +layout.svelte.
	const trigger = page.getByRole('button', { name: 'Menü' });
	const menu = page.getByRole('dialog', { name: 'Menü' });
	const unlocked = () =>
		page.evaluate(() => {
			const body = getComputedStyle(document.body);
			return body.pointerEvents !== 'none' && body.overflow !== 'hidden';
		});

	await trigger.focus();
	await page.keyboard.press('Enter');
	await expect(menu).toBeVisible();
	await expect(menu.locator(':focus')).toHaveCount(1);
	await expectContract(page);
	const close = menu.getByRole('button', { name: 'Schließen' });
	// Every control in the drawer: links, buttons, checkboxes, radios, inputs. A control's hit
	// area includes its <label>s, so a small checkbox in a 48 px label row passes.
	const controls = menu.locator(
		'a, button, input, select, textarea, [role=checkbox], [role=radio]'
	);
	for (const target of [trigger, ...(await controls.all())]) {
		const size = await target.evaluate((el) =>
			Math.max(
				...[el, ...((el as HTMLInputElement).labels ?? [])].map((e) => {
					const r = e.getBoundingClientRect();
					return Math.min(r.width, r.height);
				})
			)
		);
		// Rounded: the drawer's transform leaves subpixel noise (47.99997).
		expect(
			Math.round(size),
			await target.evaluate((el) => el.outerHTML.slice(0, 80))
		).toBeGreaterThanOrEqual(48);
	}
	await close.click();
	await expect(menu).toHaveCount(0);
	await expect(trigger).toBeFocused();

	await trigger.click();
	await expect(menu).toBeVisible();
	await page.keyboard.press('Escape');
	await expect(menu).toHaveCount(0);
	await expect(trigger).toBeFocused();

	await trigger.click();
	// Another page if there is one; a one-page app navigates to itself.
	const other = menu.locator('a:not([aria-current="page"])');
	const link = (await other.count()) ? other.first() : menu.getByRole('link').first();
	const href = await link.getAttribute('href');
	await link.click();
	await expect(page).toHaveURL(new URL(href ?? '', page.url()).href);
	await expect(page.getByRole('dialog')).toHaveCount(0);

	await trigger.click();
	await expect(menu).toBeVisible();
	await page.setViewportSize(viewports[0]);
	await expect(page.getByRole('dialog')).toHaveCount(0);
	await expect.poll(unlocked).toBe(true);
	await page.getByRole('navigation').getByRole('link').first().click();
});

test('skip link jumps past the navigation', async ({ page }) => {
	await page.setViewportSize(viewports[1]);
	await page.goto(routes[0]);
	await page.keyboard.press('Tab');
	await page.keyboard.press('Enter');
	await expect(page.locator('#main')).toBeFocused();
});

test('unknown routes use the app error page', async ({ page }) => {
	await page.goto('/does-not-exist');
	await expect(page.getByRole('heading', { name: 'Nicht gefunden' })).toBeVisible();
	await expectContract(page);
});
