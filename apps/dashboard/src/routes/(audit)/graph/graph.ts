export interface GraphNode {
	id: string;
	parentId: string | null;
	title: string;
}

export interface GraphPayload {
	coverage: Record<'roots' | 'delegations', number>;
	roots: (Record<'threadId' | 'title' | 'projectName', string> &
		Record<'descendants' | 'depth' | 'startedAtMs', number>)[];
	/** Null without roots, or when `?root=` names no root of this scope. */
	tree: { rootId: string; truncated: boolean; nodes: GraphNode[] } | null;
}
