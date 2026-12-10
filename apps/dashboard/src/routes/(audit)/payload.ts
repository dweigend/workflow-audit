import type { ComparePayload } from './compare/compare.js';
import type { ContextPayload } from './context/context.js';
import type { FilesPayload } from './files/files.js';
import type { GraphPayload } from './graph/graph.js';
import type { ReviewsPayload } from './reviews.js';
import type { WorktreesPayload } from './worktrees/worktrees.js';

/** Engine payload types (`workflow-audit dashboard-view`); the fixture is checked against them. */

/** A proportion `k / n` with its Wilson interval; all ratios are 0–1. */
export interface Rate {
	k: number;
	n: number;
	rate: number;
	low: number;
	high: number;
}

/** Where the data came from; the layout turns the flags into alerts. */
export interface Source {
	fixture: boolean;
	noStore: boolean;
	backfillRequired: boolean;
	engineFailed: boolean;
}

interface Facet {
	key: string;
	threads: number;
}

interface FiltersPayload {
	window: { startMs: number; endMs: number };
	threads: number;
	lastIngestMs: number;
	sidecar: boolean;
	projects: (Facet & { name: string })[];
	harnesses: Facet[];
	models: Facet[];
}

/** One tab per key, the shape of `--tab all`. */
export interface DatasetPayload {
	filters: FiltersPayload;
	reviews: ReviewsPayload;
	context: ContextPayload;
	worktrees: WorktreesPayload;
	files: FilesPayload;
	compare: ComparePayload;
	graph: GraphPayload;
}

export interface FlythroughPayload {
	threadId: string;
	title: string;
	projectName: string;
	harness: string;
	model: string;
	startedAtMs: number;
	endedAtMs: number | null;
	sidecar: boolean;
	capped: boolean;
	linked: { threadId: string; title: string; parent: boolean; child: boolean; review: boolean }[];
	items: {
		id: string;
		atMs: number;
		user: boolean;
		assistant: boolean;
		tool: boolean;
		toolName: string | null;
		failed: boolean;
		write: boolean;
		relPath: string | null;
		linesAdded: number | null;
		linesDeleted: number | null;
		contextTokens: number | null;
		excerpt: string | null;
		truncated: boolean;
		diff: string | null;
	}[];
}
