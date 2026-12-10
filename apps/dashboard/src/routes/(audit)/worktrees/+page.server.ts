import { loadTab } from '../engine.server.js';
import type { PageServerLoad } from './$types';

export const load: PageServerLoad = ({ url }) => loadTab('worktrees', url);
