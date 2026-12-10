type Text<K extends string> = Record<K, string>;
type Span = Record<'startMs' | 'endMs', number>;

/** `--tab worktrees`: write bursts per thread (≤ 400 on 24 lanes), overlaps (top 30) and worktrees to close. */
export interface WorktreesPayload {
	coverage: Record<'worktreeThreads' | 'repos', number>;
	zombies: (Text<'repoName' | 'branch'> & { ageHours: number; threadId: string | null })[];
	readOnly: (Text<'threadId' | 'title' | 'repoName' | 'branch'> & { startedAtMs: number })[];
	bursts: (Span & Text<'lane'> & Record<'overlap' | 'sameFile', boolean>)[];
	overlaps: (Span &
		Text<'repoName' | 'threadA' | 'threadB' | 'laneA' | 'laneB'> & { sameFiles: string[] })[];
	capped: boolean;
}
