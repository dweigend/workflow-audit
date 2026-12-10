import type { Rate } from './payload.js';

/** `--tab reviews`: outcomes are read from `review_outcomes`, never re-derived. */
export interface ReviewsPayload {
	window: { startMs: number; endMs: number };
	coverage: {
		reviews: number;
		withVerdict: number;
		hiddenUnclear: number;
		chains: number;
		markerChains: number;
	};
	/** R1, R2, R3, R4+: chains that ended in that round. */
	staircase: {
		round: string;
		entered: number;
		clean: number;
		closedUnclean: number;
		open: number;
		cumClean: Rate;
	}[];
	scopeCreep: {
		all: Rate;
		byReviewer: { reviewerKey: string; model: string; share: Rate; sparse: boolean }[];
	};
	chains: ReviewChain[];
}

export interface ReviewChain {
	chainId: string;
	threadId: string;
	title: string;
	projectName: string;
	implementerModel: string;
	reviewerModel: string;
	rounds: number;
	clean: boolean;
	closedUnclean: boolean;
	open: boolean;
	newBlockers: number;
	fromMarker: boolean;
	startedAtMs: number;
}
