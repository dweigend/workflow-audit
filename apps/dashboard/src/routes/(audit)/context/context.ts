import type { Rate } from '../payload.js';

export type Signal = 'failure' | 'errorRepeat' | 'exactRetry';
type Clock = 'direct' | 'native';
type Numbers<K extends string> = Record<K, number>;
/** A band `Rate` with `rate`, `low`, `high` null when `n` is 0 (not measurable). */
type BandRate = Pick<Rate, 'k' | 'n'> & Record<'rate' | 'low' | 'high', number | null>;

/** `<50k`, `50–100k`, `100–150k`, `>150k`; `upperTokens: null` is the open band. */
export interface Band
	extends Record<Signal, BandRate>, Numbers<'lowerTokens' | 'sessions' | 'toolCalls'> {
	upperTokens: number | null;
}

/** Threads with ≥ 3 events on each side of 150k; `sparse` below 20 pairs, null = not measurable. */
export type Contrast = Numbers<'boundaryTokens' | 'nPairs'> & { sparse: boolean } & Record<
		'earlierMean' | 'laterMean' | 'meanDelta' | 'ciLow' | 'ciHigh',
		number | null
	>;

/** `--tab context` (Track R): window-local events, `direct` and `native` never pooled. */
export interface ContextPayload {
	coverage: Numbers<'threads' | 'direct' | 'native' | 'unclocked'>;
	bands: Record<Clock, Band[]>;
	contrasts: Record<Clock, Record<Signal, Contrast>>;
	/** 80k…200k in 10k steps. */
	simulation: Numbers<'thresholdTokens' | 'threadsAffected' | 'callsAbove' | 'crossings'>[];
	threads: (Record<'threadId' | 'title' | 'projectName' | 'model', string> & {
		peakTokens: number;
		direct: boolean;
	})[];
	/** `--focus`, default the first thread; null without threads. */
	sediment: {
		threadId: string;
		direct: boolean;
		points: Numbers<
			'totalTokens' | 'toolResults' | 'assistantOutput' | 'unattributed' | 'overAttributed'
		>[];
	} | null;
}
