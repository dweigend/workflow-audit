import { execFile } from 'node:child_process';
import { existsSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import recorded from '../../../fixtures/dashboard.json';
import type { DatasetPayload, FlythroughPayload, Source } from './payload.js';

type Tab = keyof DatasetPayload;
type Sample = 'default' | 'empty';
type Loaded<T extends Tab> = { source: Source } & DatasetPayload[T];

/** Statically typed: `bun run check` fails when the engine payload and the fixture drift. */
const fixture: {
	default: DatasetPayload;
	empty: DatasetPayload;
	flythrough: Record<string, FlythroughPayload>;
} = recorded;

const WINDOWS = ['24h', '7d', '30d', 'all'];
const FILTERS_TTL_MS = 60_000;
const memo = new Map<string, { at: number; value: unknown }>();

/** `WORKFLOW_AUDIT_BIN`, else the nearest `.venv/bin/workflow-audit` above this file, else PATH. */
function binary() {
	if (process.env.WORKFLOW_AUDIT_BIN) return process.env.WORKFLOW_AUDIT_BIN;
	for (let dir = dirname(fileURLToPath(import.meta.url)); ; dir = dirname(dir)) {
		const candidate = join(dir, '.venv', 'bin', 'workflow-audit');
		if (existsSync(candidate)) return candidate;
		if (dir === dirname(dir)) return 'workflow-audit';
	}
}

/** Parsed stdout of `dashboard-view`, or null on any failure (missing binary, exit, timeout). */
function run(args: string[]): Promise<object | null> {
	const dataDir = process.env.WORKFLOW_AUDIT_DATA_DIR
		? ['--data-dir', process.env.WORKFLOW_AUDIT_DATA_DIR]
		: [];
	const options = { maxBuffer: 64 * 1024 * 1024, timeout: 30_000 };
	return new Promise((done) =>
		execFile(binary(), ['dashboard-view', ...args, ...dataDir], options, (error, stdout) => {
			try {
				done(error ? null : JSON.parse(stdout));
			} catch {
				done(null);
			}
		})
	);
}

/** Engine result in the payload envelope; never throws and never carries message text. */
async function query<T>(args: string[], project: string | null, sample: (set: Sample) => T) {
	const source: Source = {
		fixture: false,
		noStore: false,
		backfillRequired: false,
		engineFailed: false
	};
	const known = !project || fixture.default.filters.projects.some((p) => p.key === project);
	const demo = () => ({
		source: { ...source, fixture: true },
		payload: sample(known ? 'default' : 'empty')
	});
	if (process.env.WORKFLOW_AUDIT_FIXTURE === '1') return demo();
	const out = await run(args);
	if (!out) return { source: { ...source, engineFailed: true }, payload: sample('empty') };
	if ('unavailable' in out) {
		const reason = out.unavailable as Partial<Source> & { noThread?: boolean };
		if (reason.noThread) return { source, payload: sample('empty') };
		if (reason.noStore) return { ...demo(), source: { ...source, fixture: true, noStore: true } };
		return { source: { ...source, backfillRequired: true }, payload: sample('empty') };
	}
	return { source, payload: out as T };
}

/** One tab for the URL's window and filters; `filters` is memoised for a minute. */
export async function loadTab<T extends Tab>(tab: T, url: URL): Promise<Loaded<T>> {
	const param = (key: string) => url.searchParams.get(key) || null;
	const window = param('window');
	const args = ['--tab', tab, '--window', window && WINDOWS.includes(window) ? window : '30d'];
	for (const key of ['project', 'harness', 'model']) {
		const value = param(key);
		if (value) args.push(`--${key}`, value);
	}
	const focus = param('focus');
	if (tab === 'context' && focus) args.push('--focus', focus);
	const root = param('root');
	if (tab === 'graph' && root) args.push('--root', root);
	const key = args.join('\0');
	const hit = memo.get(key);
	if (tab === 'filters' && hit && Date.now() - hit.at < FILTERS_TTL_MS)
		return hit.value as Loaded<T>;
	const { source, payload } = await query(args, param('project'), (set) => fixture[set][tab]);
	const value = { source, ...payload };
	if (tab === 'filters' && !source.engineFailed) memo.set(key, { at: Date.now(), value });
	return value;
}

/** The Flythrough of one thread, or `flythrough: null` when it is unknown. */
export async function loadFlythrough(id: string) {
	const { source, payload } = await query(['--thread', id], null, (set) =>
		set === 'default' ? (fixture.flythrough[id] ?? null) : null
	);
	return { source, flythrough: payload };
}
