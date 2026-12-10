import type { Rate } from '../payload.js';

type Interval = Record<'low' | 'high', number | null>;
type Driver = Interval & { rho: number | null; n: number; sparse: boolean };
export type DriverKey =
	| 'contextPeak'
	| 'reviewRounds'
	| 'worktree'
	| 'delegationDepth'
	| 'distinctFiles'
	| 'threadTokens';

export interface ComparePayload {
	coverage: Record<'threads' | 'chains', number>;
	drivers: Record<DriverKey, Driver>;
	models: (Interval &
		Record<'threads' | 'observed' | 'expected', number> & {
			model: string;
			ratio: number | null;
			sparse: boolean;
		})[];
	dyads: (Record<'implementerModel' | 'reviewerModel', string> & {
		chains: number;
		cleanByR2: Rate;
		medianRounds: number;
		sparse: boolean;
	})[];
}
