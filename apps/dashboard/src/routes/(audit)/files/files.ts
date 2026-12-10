import type { Rate } from '../payload.js';

type Numbers<K extends string> = Record<K, number>;
type Text<K extends string> = Record<K, string>;
type Loc<K extends string> = Record<K, number | null>; // null: not measured, never 0

export interface FilesPayload {
	coverage: Numbers<'sessions' | 'evaluable' | 'writeEvents'> & {
		locCoverage: number | null;
		excluded: Numbers<'lock' | 'generated' | 'assets'>;
	};
	concentrated: Rate;
	repeatGrowth: Rate;
	corroborated: number;
	sessions: (Loc<'netLoc'> &
		Record<'concentrated' | 'repeatGrowth', boolean> & { repeatEditShare: number })[];
	magnets: (Loc<'netLoc' | 'deepGrowthLoc'> &
		Numbers<'sessions' | 'deepWrites'> &
		Text<'relPath' | 'projectName' | 'threadId'>)[];
	coupling: (Numbers<'sharedBaskets' | 'jaccard'> &
		Text<'fileA' | 'fileB' | 'projectName'> & { commitGrain: boolean })[];
}
