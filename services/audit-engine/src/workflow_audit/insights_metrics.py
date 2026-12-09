"""SQL-backed Stage 1.5 metrics. Only grouped and bounded results leave SQLite."""

import json
import sqlite3
from collections import Counter, defaultdict
from statistics import median

from .insights_db import (
    WRITES,
    Row,
    Scope,
    collection,
    prepare_files,
    prepare_signals,
    prepare_turns,
    ratio,
    rows,
    verification_coverage,
)

DAY_MS = 86_400_000


def carry_cost(db: sqlite3.Connection, scope: Scope) -> Row:
    prepare_files(db, scope)
    prepare_signals(db, scope)
    db.execute(
        """CREATE TEMP TABLE carried AS
           WITH timeline AS (
             SELECT s.thread_id, s.span_id, s.tool_name, s.kind, s.result_tokens_est,
                    CASE WHEN s.kind IN ('tool','tool_substep','system')
                         THEN s.started_at_ms+coalesce(s.duration_ms,0)
                         ELSE s.started_at_ms END AS at,
                    sum(s.kind='compaction') OVER (
                      PARTITION BY s.thread_id ORDER BY
                        CASE WHEN s.kind IN ('tool','tool_substep','system')
                             THEN s.started_at_ms+coalesce(s.duration_ms,0)
                             ELSE s.started_at_ms END, s.span_id
                      ROWS UNBOUNDED PRECEDING) AS segment
             FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
               AND s.started_at_ms BETWEEN :start AND :end
             WHERE s.kind IN ('llm','compaction')
                OR s.kind IN ('tool','tool_substep','system') AND s.result_tokens_est>0
                  AND (s.kind<>'tool_substep' OR NOT EXISTS (
                    SELECT 1 FROM spans p WHERE p.span_id=s.parent_span_id AND p.result_tokens_est>0
                  ))
           ), remaining AS (
             SELECT *, count(*) FILTER (WHERE kind='llm') OVER (
                        PARTITION BY thread_id, segment ORDER BY at, span_id
                        ROWS BETWEEN 1 FOLLOWING AND UNBOUNDED FOLLOWING) AS later_turns
             FROM timeline
           )
           SELECT *, result_tokens_est*(1+later_turns) AS cost
           FROM remaining WHERE kind IN ('tool','tool_substep','system') AND result_tokens_est>0""",
        scope.params(),
    )
    db.execute(
        """CREATE TEMP TABLE context_samples AS
           WITH measured AS (
             SELECT s.thread_id, s.started_at_ms, s.span_id,
               coalesce(nullif(s.context_total_tokens, 0), CASE
                 WHEN NOT c.is_t3 AND s.harness='claude_code'
                 THEN coalesce(s.input_tokens,0)+coalesce(s.cache_read_tokens,0)
                      +coalesce(s.cache_write_tokens,0)
               END) AS context_tokens
             FROM cohort c CROSS JOIN spans s ON s.thread_id=c.thread_id
               AND s.started_at_ms BETWEEN :start AND :end
             WHERE s.kind='llm'
           )
           SELECT * FROM measured WHERE context_tokens>0""",
        scope.params(),
    )
    db.execute(
        "CREATE INDEX context_samples_thread ON context_samples(thread_id,started_at_ms)"
    )
    db.execute(
        """CREATE TEMP TABLE context_usage AS
           WITH ranked AS (
             SELECT *, row_number() OVER (
                PARTITION BY thread_id ORDER BY started_at_ms, span_id) AS position
             FROM context_samples
           )
           SELECT thread_id, max(context_tokens) AS peak,
                  max(context_tokens) FILTER (WHERE position=1) AS initial
           FROM ranked GROUP BY thread_id""",
    )
    db.execute(
        """CREATE TEMP TABLE carry_threads AS
           WITH totals AS (SELECT thread_id, sum(cost) AS cost FROM carried GROUP BY thread_id)
           SELECT c.thread_id, c.title, c.model,c.project_name, coalesce(t.cost,0) AS cost,
                  u.peak, u.initial, round(1.0*u.peak/u.initial,4) AS growth
           FROM cohort c LEFT JOIN totals t USING(thread_id)
           LEFT JOIN context_usage u USING(thread_id)"""
    )
    return {
        "evidenceLevel": "E1",
        "carryCostBasis": "Result tokens multiplied by one plus remaining observed LLM turns. "
        "Turn units are T3 aggregate turns, native API calls, or native LLM spans.",
        "contextGrowthBasis": "Peak observed context divided by the first nonzero context in the window.",
        "contextTimelineBasis": "Last 30 measured calls per highest-peak thread. "
        "Uses explicit context totals or fresh plus cached native Claude input.",
        "summary": rows(
            db,
            """SELECT count(*) AS measuredResults, coalesce(sum(cost),0) AS carryCostTokens,
                      (SELECT max(peak) FROM context_usage) AS peakContextTokens,
                      (SELECT max(growth) FROM carry_threads) AS maxContextGrowthRatio
               FROM carried""",
            scope,
        ),
        "toolResults": rows(
            db,
            """SELECT t.thread_id AS threadId,t.title,t.project_name AS projectName,r.span_id AS spanId,
                      coalesce(r.tool_name, 'Tool result') AS tool,
                      r.result_tokens_est AS resultTokensEst, r.later_turns AS remainingLlmTurns,
                      t.llm_turn_unit AS llmTurnUnit,
                      r.cost AS carryCostTokens
               FROM carried r JOIN cohort t USING(thread_id)
               ORDER BY r.cost DESC, r.span_id LIMIT :limit""",
            scope,
        ),
        "threads": rows(
            db,
            """SELECT thread_id AS threadId,title,model,project_name AS projectName,cost AS carryCostTokens,
                      initial AS initialContextTokens, peak AS peakContextTokens,
                      growth AS contextGrowthRatio
               FROM carry_threads WHERE cost>0 OR peak IS NOT NULL
               ORDER BY cost DESC, peak DESC, thread_id LIMIT :limit""",
            scope,
        ),
        "quartiles": _carry_quartiles(db, scope),
        "contextTimeline": rows(
            db,
            """WITH ranked AS (
                 SELECT s.*,row_number() OVER (PARTITION BY s.thread_id
                            ORDER BY started_at_ms DESC,span_id DESC) AS position
                 FROM (SELECT thread_id,peak FROM context_usage
                       ORDER BY peak DESC,thread_id LIMIT :limit) c
                 CROSS JOIN context_samples s USING(thread_id)
               )
               SELECT r.thread_id AS threadId,c.project_name AS projectName,r.started_at_ms AS startedAtMs,
                      r.span_id AS spanId,r.context_tokens AS contextTotalTokens,c.llm_turn_unit AS llmTurnUnit
               FROM ranked r JOIN cohort c USING(thread_id)
               WHERE position<=30 ORDER BY threadId,startedAtMs,spanId""",
            scope,
        ),
    }


def _carry_quartiles(db: sqlite3.Connection, scope: Scope) -> list[Row]:
    return rows(
        db,
        f"""WITH cohorts AS (
             SELECT *, ntile(4) OVER (ORDER BY cost, thread_id) AS quartile
             FROM carry_threads WHERE cost>0
           ), errors AS (
             SELECT thread_id, count(*) AS n FROM signals
             WHERE mode='identical_error_retry' GROUP BY thread_id
           ), compactions AS (
             SELECT c.thread_id, count(*) AS n FROM cohorts c
             CROSS JOIN spans s ON s.thread_id=c.thread_id AND s.kind='compaction'
               AND s.started_at_ms BETWEEN :start AND :end GROUP BY c.thread_id
           ), repeats AS (
             SELECT thread_id, sum(n-1) AS n FROM (
               SELECT thread_id, count(*) AS n FROM file_events
               WHERE op IN {WRITES} GROUP BY thread_id, rel_path HAVING count(*)>1
             ) GROUP BY thread_id
           )
           SELECT quartile, count(*) AS threads, min(cost) AS minCarryCostTokens,
                  max(cost) AS maxCarryCostTokens,
                  round(avg(coalesce(errors.n,0)),4) AS errorRetriesPerThread,
                  round(avg(coalesce(compactions.n,0)),4) AS compactionsPerThread,
                  round(avg(coalesce(repeats.n,0)),4) AS reEditsPerThread,
                  round(avg(coalesce(errors.n,0)>0),4) AS errorRetryThreadRate,
                  round(avg(coalesce(compactions.n,0)>0),4) AS compactionThreadRate,
                  round(avg(coalesce(repeats.n,0)>0),4) AS reEditThreadRate
           FROM cohorts LEFT JOIN errors USING(thread_id)
           LEFT JOIN compactions USING(thread_id) LEFT JOIN repeats USING(thread_id)
           GROUP BY quartile ORDER BY quartile""",
        scope,
    )


LOC = """sum(added-deleted) AS netLoc, sum(added+deleted) AS grossLoc,
         sum(CASE WHEN bucket='feature_prod' THEN added+deleted ELSE 0 END) AS featureProdLoc,
         sum(CASE WHEN bucket='non_feature' THEN added+deleted ELSE 0 END) AS nonFeatureLoc,
         sum(CASE WHEN bucket='within_thread_rework' THEN added+deleted ELSE 0 END) AS reworkLoc,
         count(*) FILTER (WHERE measured) AS measuredEdits"""
EDIT_NUMBER = (
    "row_number() OVER (PARTITION BY f.thread_id,f.rel_path ORDER BY f.at,f.span_id)"
)


def _churn_edits(db: sqlite3.Connection) -> None:
    db.execute(
        f"""CREATE TEMP TABLE churn_edits AS
            WITH ranked AS (
              SELECT f.*, c.title, c.project_key,c.project_name,
                     coalesce(c.project_key,c.root_hash,c.thread_id) AS workspace,
                     coalesce(f.lines_added,0) AS added, coalesce(f.lines_deleted,0) AS deleted,
                     f.lines_added IS NOT NULL OR f.lines_deleted IS NOT NULL AS measured,
                     {EDIT_NUMBER} AS edit_number
              FROM file_events f JOIN cohort c USING(thread_id) WHERE f.op IN {WRITES}
            )
            SELECT r.*, coalesce(json_extract(s.span_json,'$.turnId'),
                    (SELECT u.span_id FROM spans u WHERE u.thread_id=r.thread_id
                     AND u.started_at_ms<=r.at AND u.kind IN ('turn','user')
                     ORDER BY u.started_at_ms DESC,u.span_id DESC LIMIT 1), r.span_id) AS turn_id,
                   CASE WHEN edit_number>1 THEN 'within_thread_rework'
                        WHEN file_class='prod' THEN 'feature_prod'
                        ELSE 'non_feature' END AS bucket
            FROM ranked r JOIN spans s ON s.span_id=r.span_id"""
    )
    db.execute("CREATE INDEX churn_workspace ON churn_edits(workspace,rel_path)")
    db.execute("CREATE INDEX churn_thread_file ON churn_edits(thread_id,rel_path,at)")


def _depths(db: sqlite3.Connection) -> None:
    parents = {
        row[0]: row[1]
        for row in db.execute(
            """SELECT i.thread_id, coalesce(d.parent_thread_id,i.parent_thread_id)
               FROM inventory i LEFT JOIN delegation_links d ON i.thread_id=d.child_thread_id
                 AND d.position=1"""
        )
    }
    parents.update(db.execute("SELECT thread_id,parent_id FROM sessions"))
    depths: dict[str, int] = {}
    for thread in parents:
        path: dict[str, int] = {}
        node = thread
        while node in parents and node not in depths and node not in path:
            path[node] = len(path)
            node = parents[node]
        if node in path:
            for cyclic in list(path)[path[node] :]:
                depths[cyclic] = 0
                del path[cyclic]
        depth = depths.get(node, -1)
        for ancestor in reversed(path):
            depth += 1
            depths[ancestor] = depth
    db.execute(
        "CREATE TEMP TABLE session_depths (thread_id TEXT PRIMARY KEY, depth INTEGER)"
    )
    db.executemany("INSERT INTO session_depths VALUES (?,?)", depths.items())


def _commit_bursts(db: sqlite3.Connection, scope: Scope) -> list[Row]:
    return rows(
        db,
        """WITH candidates AS (
             SELECT g.* FROM git_commits g WHERE g.committed_at_ms BETWEEN :start AND :end
               AND g.insertions IS NOT NULL AND (
                 (:project IS NULL AND :model IS NULL AND :harness IS NULL)
                 OR ((:model IS NULL AND :harness IS NULL) AND g.repo_key=:project)
                 OR EXISTS (SELECT 1 FROM cohort c WHERE c.root_hash=g.repo_root_hash)
               )
           ), overlaps AS (
             SELECT g.repo_key,g.commit_sha,e.thread_id,f.rel_path,
                    max(e.edit_number>1) AS reedited
             FROM candidates g JOIN git_commit_files f USING(repo_key,commit_sha)
             JOIN cohort c ON c.root_hash=g.repo_root_hash
             JOIN churn_edits e ON e.thread_id=c.thread_id AND e.rel_path=f.rel_path
                AND e.at<=g.committed_at_ms AND e.at>=g.committed_at_ms-3600000
             GROUP BY g.repo_key,g.commit_sha,e.thread_id,f.rel_path
           ), assignment AS (
             SELECT repo_key,commit_sha,min(thread_id) AS threadId
             FROM overlaps GROUP BY repo_key,commit_sha HAVING count(DISTINCT thread_id)=1
           ), estimated AS (
             SELECT f.repo_key,f.commit_sha,a.threadId,
                    sum((coalesce(f.insertions,0)+coalesce(f.deletions,0))*coalesce(o.reedited,0))
                      AS reworkLoc,
                    sum((coalesce(f.insertions,0)+coalesce(f.deletions,0))*
                        coalesce(o.reedited,0)*(f.file_class='prod')) AS prodRework
             FROM assignment a JOIN git_commit_files f USING(repo_key,commit_sha)
             LEFT JOIN overlaps o USING(repo_key,commit_sha,rel_path)
             GROUP BY f.repo_key,f.commit_sha,a.threadId
           )
           SELECT g.repo_key AS repo,g.commit_sha AS commitSha,g.committed_at_ms AS committedAtMs,
                  g.files_changed AS filesChanged,g.insertions-coalesce(g.deletions,0) AS netLoc,
                  g.insertions+coalesce(g.deletions,0) AS grossLoc,
                  g.prod_insertions+g.prod_deletions-coalesce(e.prodRework,0) AS featureProdLoc,
                  g.insertions+coalesce(g.deletions,0)-g.prod_insertions-g.prod_deletions
                    -coalesce(e.reworkLoc-e.prodRework,0) AS nonFeatureLoc,
                  e.reworkLoc,e.threadId AS coincidentThreadId,
                  coalesce(c.project_name,(SELECT min(project_name) FROM sessions
                    WHERE root_hash=g.repo_root_hash)) AS projectName
           FROM candidates g LEFT JOIN estimated e USING(repo_key,commit_sha)
           LEFT JOIN cohort c ON c.thread_id=e.threadId
           WHERE (:model IS NULL AND :harness IS NULL) OR e.threadId IS NOT NULL
           ORDER BY grossLoc DESC,repo,commitSha LIMIT :limit""",
        scope,
    )


def churn(db: sqlite3.Connection, scope: Scope) -> Row:
    prepare_files(db, scope)
    _churn_edits(db)
    _depths(db)
    _prepare_stability(db)
    bucket_ms = DAY_MS if scope.end_ms - scope.start_ms <= 45 * DAY_MS else 7 * DAY_MS
    return {
        "evidenceLevel": "E1",
        "bucketDays": bucket_ms // DAY_MS,
        "editBucketBasis": "Repeat writes to the same file within a thread take precedence over file class.",
        "commitReworkBasis": "An estimate from an unambiguous thread with matching repo, file, and edits within the preceding hour.",
        "couplingBasis": "Jaccard overlap across turns with at most 50 changed files, requiring two shared turns.",
        "totals": rows(db, f"SELECT count(*) AS edits, {LOC} FROM churn_edits", scope),
        "turnBursts": rows(
            db,
            f"""SELECT thread_id AS threadId,title,project_name AS projectName,turn_id AS turnId,min(at) AS startedAtMs,
                       count(DISTINCT rel_path) AS touchedFiles, {LOC}
                FROM churn_edits GROUP BY thread_id,turn_id HAVING grossLoc>0
                ORDER BY grossLoc DESC, thread_id, turn_id LIMIT :limit""",
            scope,
        ),
        "threadBursts": rows(
            db,
            f"""SELECT thread_id AS threadId,title,project_name AS projectName,count(DISTINCT rel_path) AS touchedFiles,{LOC}
                FROM churn_edits GROUP BY thread_id HAVING grossLoc>0
                ORDER BY grossLoc DESC, thread_id LIMIT :limit""",
            scope,
        ),
        "commitBursts": _commit_bursts(db, scope),
        "complexityTrend": _complexity_trend(db, scope, bucket_ms),
        "stabilityBreakdown": rows(
            db,
            "SELECT classification,count(*) AS files FROM file_stability GROUP BY 1 ORDER BY 1",
            scope,
        ),
        "fileStability": rows(
            db,
            """SELECT project,projectName,file,edits,withinThreadReEdits,crossThreadRevisits,grossLoc,netLoc,
                      rewriteRatio,createdFileGrowthRatio,classification
               FROM file_stability ORDER BY rewriteRatio DESC,withinThreadReEdits DESC,
                    crossThreadRevisits DESC,grossLoc DESC,workspace,file LIMIT :limit""",
            scope,
        ),
        "changeCoupling": _coupling(db, scope),
    }


def _complexity_trend(
    db: sqlite3.Connection, scope: Scope, bucket_ms: int
) -> list[Row]:
    return rows(
        db,
        f"""SELECT strftime('%Y-%m-%d', (e.at/{bucket_ms})*{bucket_ms}/1000,
                            'unixepoch') AS utcBucket,
                  count(DISTINCT json_array(workspace,rel_path)) AS touchedFiles,
                  count(DISTINCT e.thread_id) AS writerThreads, max(d.depth) AS maxDelegationDepth,
                  round(1.0*sum((added+deleted)*(file_class='test')) /
                            sum((added+deleted)*(file_class='prod')),4) AS testToProdChurnRatio,
                  {LOC}
           FROM churn_edits e JOIN session_depths d USING(thread_id)
           GROUP BY e.at/{bucket_ms} ORDER BY e.at/{bucket_ms}""",
        scope,
    )


def _prepare_stability(db: sqlite3.Connection) -> None:
    db.execute(
        """CREATE TEMP TABLE file_stability AS
           WITH files AS (
             SELECT project_key AS project,min(project_name) AS projectName,workspace,rel_path AS file,
                    count(*) AS edits, sum(edit_number>1) AS withinThreadReEdits,
                    count(DISTINCT thread_id)-1 AS crossThreadRevisits,
                    sum(added+deleted) AS grossLoc, sum(added-deleted) AS netLoc,
                    sum(added+deleted) FILTER (WHERE edit_number>1) AS rewritten,
                    min(added-deleted) FILTER (WHERE op IN ('create','write') AND edit_number=1)
                      AS initialCreatedNetLoc
             FROM churn_edits GROUP BY workspace,rel_path
           )
           SELECT project,projectName,workspace,file,edits,withinThreadReEdits,crossThreadRevisits,grossLoc,netLoc,
                  round(1.0*coalesce(rewritten,0)/grossLoc,4) AS rewriteRatio,
                  CASE WHEN crossThreadRevisits=0 AND initialCreatedNetLoc>0
                       THEN round(1.0*netLoc/initialCreatedNetLoc,4) END AS createdFileGrowthRatio,
                  CASE WHEN edits=1 THEN 'stable_once'
                       WHEN crossThreadRevisits>=2 OR withinThreadReEdits>=3
                            OR (withinThreadReEdits>=2 AND coalesce(rewritten,0)*2>=grossLoc
                                AND grossLoc>0) THEN 'reedit_drift'
                       ELSE 'focused_iteration' END AS classification
           FROM files"""
    )


def _coupling(db: sqlite3.Connection, scope: Scope) -> list[Row]:
    return rows(
        db,
        """WITH files AS MATERIALIZED (
             SELECT DISTINCT thread_id,turn_id,workspace,project_key,rel_path FROM churn_edits
           ), turn_sizes AS (
             SELECT thread_id,turn_id,count(*) AS n FROM files GROUP BY thread_id,turn_id
           ), eligible AS MATERIALIZED (
             SELECT f.* FROM files f JOIN turn_sizes t USING(thread_id,turn_id) WHERE t.n<=50
           ), frequencies AS (
             SELECT workspace,rel_path,count(*) AS n FROM eligible GROUP BY workspace,rel_path
           ), pairs AS (
             SELECT x.workspace, x.project_key, x.rel_path AS path_a, y.rel_path AS path_b,
                    count(*) AS shared_turns
             FROM eligible x JOIN eligible y ON x.thread_id=y.thread_id AND x.turn_id=y.turn_id
                AND x.rel_path<y.rel_path
             GROUP BY x.workspace,x.rel_path,y.rel_path HAVING count(*)>=2
           )
           SELECT p.project_key AS project, path_a AS fileA, path_b AS fileB,
                  shared_turns AS sharedTurns,
                  round(1.0*shared_turns/(a.n+b.n-shared_turns),4) AS couplingRatio
           FROM pairs p JOIN frequencies a ON a.workspace=p.workspace AND a.rel_path=p.path_a
           JOIN frequencies b ON b.workspace=p.workspace AND b.rel_path=p.path_b
           ORDER BY shared_turns DESC,couplingRatio DESC,p.workspace,fileA,fileB LIMIT :limit""",
        scope,
    )


def worktrees(db: sqlite3.Connection, scope: Scope) -> Row:
    prepare_files(db, scope, all_writers=True)
    db.execute(
        f"""CREATE TEMP TABLE writers AS
           WITH mutations AS (
             SELECT DISTINCT thread_id,span_id,at,at+coalesce(duration_ms,0) AS ended_at
             FROM file_events WHERE op IN {WRITES}
           )
           SELECT m.thread_id,c.root_hash,c.project_key,c.native_session_id,c.harness,
                  count(*) AS writes,min(m.at) AS first_at,max(m.ended_at) AS last_at
           FROM mutations m JOIN sessions c USING(thread_id) GROUP BY m.thread_id"""
    )
    db.execute("CREATE UNIQUE INDEX writers_id ON writers(thread_id)")
    db.execute("CREATE INDEX writers_root ON writers(root_hash, first_at)")
    db.execute("CREATE INDEX writers_project ON writers(project_key, first_at)")
    overlap = """
        AND (c.native_session_id IS NULL OR peer.native_session_id IS NOT c.native_session_id
             OR peer.harness<>c.harness)
        AND peer.first_at<=w.last_at AND peer.last_at>=w.first_at
    """
    db.execute(
        f"""CREATE TEMP TABLE worktree_cases AS
           WITH candidates AS (
             SELECT c.*,coalesce(w.writes,0) AS writes,w.first_at,w.last_at,
                    coalesce(
                      (SELECT peer.thread_id FROM writers peer
                       WHERE peer.root_hash=c.root_hash AND peer.thread_id<>c.thread_id
                         AND peer.thread_id IS NOT c.sibling_id
                         {overlap}
                       ORDER BY peer.first_at,peer.thread_id LIMIT 1),
                      (SELECT peer.thread_id FROM writers peer
                       WHERE peer.project_key=c.project_key AND peer.thread_id<>c.thread_id
                         AND peer.thread_id IS NOT c.sibling_id
                         {overlap}
                       ORDER BY peer.first_at,peer.thread_id LIMIT 1)
                    ) AS concurrent_writer
             FROM cohort c LEFT JOIN writers w USING(thread_id)
             WHERE c.worktree OR c.strategy IN ('worktree','existing_worktree')
                OR c.trigger='git_worktree_add'
           )
           SELECT *, CASE WHEN writes=0 THEN 'read_only_worktree'
                          WHEN concurrent_writer IS NOT NULL THEN 'justified_concurrent_write'
                          ELSE 'single_writer_overhead' END AS classification
           FROM candidates"""
    )
    return {
        "evidenceLevel": "E1",
        "overlapBasis": "Intersecting thread write windows in the same workspace or project, "
        "from the first observed write start to the last observed write end.",
        "classifications": rows(
            db,
            "SELECT classification, count(*) AS threads FROM worktree_cases GROUP BY 1 ORDER BY 1",
            scope,
        ),
        "breakdown": rows(
            db,
            """SELECT coalesce(strategy,'unknown') AS worktreeStrategy,
                      coalesce(trigger,'unknown') AS worktreeTrigger, role,harness,
                      project_key AS project,classification,count(*) AS threads,min(project_name) AS projectName
               FROM worktree_cases GROUP BY 1,2,3,4,5,6
               ORDER BY threads DESC,1,2,3,4,5,6 LIMIT :limit""",
            scope,
        ),
        "examples": rows(
            db,
            """SELECT thread_id AS threadId,title,project_name AS projectName,branch,classification,writes,
                      root_hash IS NOT NULL OR project_key IS NOT NULL AS workspaceKnown,
                      concurrent_writer AS concurrentWriterThreadId
               FROM worktree_cases ORDER BY writes DESC,thread_id LIMIT :limit""",
            scope,
        ),
        "branchLanes": _worktree_lanes(db, scope),
    }


def _worktree_lanes(db: sqlite3.Connection, scope: Scope) -> list[Row]:
    if not db.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='git_branch_lanes'"
    ).fetchone():
        return []
    return rows(
        db,
        """SELECT g.repo_key AS repo,g.lane_id AS laneId,g.branch,g.base_sha AS baseSha,g.head_sha AS headSha,
                  g.worktree_path_hash AS worktreePathHash,g.created_at_ms AS createdAtMs,
                  g.merged_at_ms AS mergedAtMs,g.branch_deleted_at_ms AS branchDeletedAtMs,
                  g.worktree_removed_at_ms AS worktreeRemovedAtMs,g.status,
                  g.commit_count AS commitCount,g.net_loc AS netLoc,g.is_read_only AS isReadOnly,
                  g.thread_id AS threadId,t.project_name AS projectName
           FROM git_branch_lanes g LEFT JOIN inventory t ON t.thread_id=g.thread_id
           WHERE ((:project IS NULL OR :project=g.repo_key) AND :model IS NULL AND :harness IS NULL
                   OR EXISTS (SELECT 1 FROM cohort c WHERE g.thread_id IN (c.thread_id,c.t3_thread_id)))
             AND (g.status='still_open' OR max(coalesce(g.merged_at_ms,0),
                    coalesce(g.branch_deleted_at_ms,0),coalesce(g.worktree_removed_at_ms,0),
                    coalesce(t.updated_at_ms,0)) BETWEEN :start AND :end)
           ORDER BY coalesce(g.created_at_ms,t.started_at_ms) DESC,g.repo_key,g.lane_id LIMIT :limit""",
        scope,
    )


def _prepare_pairs(db: sqlite3.Connection) -> None:
    db.execute(
        "CREATE INDEX sessions_parent_role ON sessions(parent_id, role, started_at_ms)"
    )
    db.execute(
        f"""CREATE TEMP TABLE review_pairs AS
           WITH matched AS (
             SELECT r.thread_id,r.llm_turn_unit,
                    coalesce(r.model,o.reviewer_model) AS reviewer_model,o.implementer_model,
                    coalesce(
                      CASE WHEN p.role='implementation' THEN p.thread_id END,
                      (SELECT i.thread_id FROM sessions i
                       WHERE i.role='implementation' AND i.parent_id=r.parent_id
                         AND i.started_at_ms<=r.started_at_ms AND i.model IS NOT NULL
                       ORDER BY i.started_at_ms DESC,i.thread_id LIMIT 1),
                      CASE WHEN EXISTS (
                        SELECT 1 FROM span_file_ops f JOIN spans s ON s.span_id=f.span_id
                        WHERE f.thread_id=p.thread_id AND f.op IN {WRITES} AND s.kind<>'checkpoint'
                          AND s.started_at_ms BETWEEN p.started_at_ms AND r.started_at_ms
                      ) THEN p.thread_id END
                    ) AS implementer_id
             FROM cohort r LEFT JOIN sessions p ON p.thread_id=r.parent_id
             LEFT JOIN review_outcomes o ON o.thread_id=r.t3_thread_id
             WHERE r.role='review' AND r.t3_thread_id IS NOT NULL
           )
           SELECT m.thread_id,m.llm_turn_unit,m.reviewer_model,m.implementer_id,
                  coalesce(m.implementer_model,p.model) AS implementer_model FROM matched m
           LEFT JOIN sessions p ON p.thread_id=m.implementer_id"""
    )
    db.execute("CREATE UNIQUE INDEX pairs_review ON review_pairs(thread_id)")


def _rollup_total(rollup: list[Row], role: str, metric: str) -> int | None:
    values = [row[metric] for row in rollup if row["role"] == role]
    integers = [value for value in values if isinstance(value, int)]
    return sum(integers) if integers else None


def _review_impact(db: sqlite3.Connection, scope: Scope) -> list[Row]:
    observations = db.execute(
        f"""WITH review_windows AS (
              SELECT o.*,coalesce(p.reviewer_model,o.reviewer_model) AS model,
                     coalesce((SELECT min(n.started_at_ms) FROM review_outcomes n
                               WHERE n.parent_thread_id=o.parent_thread_id
                                 AND n.started_at_ms>o.completed_at_ms),:end+1) AS next_at,
                     c.parent_id,p.implementer_id
              FROM review_pairs p JOIN cohort c USING(thread_id)
              JOIN review_outcomes o ON c.t3_thread_id=o.thread_id
              WHERE coalesce(o.completed_at_ms,o.started_at_ms) BETWEEN :start AND :end
            )
            SELECT o.model,min(o.round_index,4),o.verdict,o.score_10,
                   (SELECT sum(coalesce(f.lines_added,0)-coalesce(f.lines_deleted,0))
                    FROM sessions i JOIN span_file_ops f ON f.thread_id=i.thread_id JOIN spans s USING(span_id)
                    WHERE (i.thread_id IN (o.parent_id,o.implementer_id)
                        OR (i.parent_id=o.parent_id AND i.role='implementation'))
                      AND (:source<>'all' OR i.is_t3 OR i.sibling_id IS NULL)
                      AND f.op IN {WRITES} AND s.kind<>'checkpoint'
                      AND (f.lines_added IS NOT NULL OR f.lines_deleted IS NOT NULL)
                      AND s.started_at_ms>o.completed_at_ms AND s.started_at_ms<o.next_at
                      AND s.started_at_ms<=:end) AS post_loc
            FROM review_windows o""",
        scope.params(),
    )
    groups: dict[tuple[str, int], list[tuple[str, float | None, int | None]]] = (
        defaultdict(list)
    )
    for model, round_index, verdict, score, net_loc in observations:
        groups[model or "Unknown model", round_index or 1].append(
            (verdict, score, net_loc)
        )
    result: list[Row] = []
    for (model, round_index), values in sorted(groups.items()):
        changes = [net_loc for _, _, net_loc in values if net_loc is not None]
        scores = [score for _, score, _ in values if score is not None]
        decided = sum(verdict in {"clean", "blocker"} for verdict, _, _ in values)
        result.append(
            {
                "reviewerModel": model,
                "round": f"R{round_index}{'+' if round_index == 4 else ''}",
                "n": len(values),
                "decidedReviews": decided,
                "otherReviews": len(values) - decided,
                "measuredPostReviews": len(changes),
                "medianPostNetLoc": median(changes) if changes else None,
                "pctGrew": ratio(100 * sum(loc > 0 for loc in changes), len(changes)),
                "pctShrank": ratio(100 * sum(loc < 0 for loc in changes), len(changes)),
                "cleanRate": ratio(
                    sum(verdict == "clean" for verdict, _, _ in values), decided
                ),
                "medianScore10": median(scores) if scores else None,
            }
        )
    return result


def _review_amplification(rollup: list[Row]) -> list[Row]:
    by_unit: dict[str, list[Row]] = defaultdict(list)
    for row in rollup:
        by_unit[str(row["llmTurnUnit"])].append(row)
    result = []
    for unit, roles in sorted(by_unit.items()):
        amplification: Row = {"llmTurnUnit": unit}
        for metric, field in (
            ("sessions", "sessionRatio"),
            ("llmTurns", "llmTurnRatio"),
            ("cacheWriteTokens", "cacheWriteRatio"),
        ):
            review = _rollup_total(roles, "review", metric)
            main = _rollup_total(roles, "main_root", metric)
            if review is None and metric != "cacheWriteTokens":
                review = 0
            amplification[field] = (
                ratio(review, main) if review is not None and main else None
            )
        result.append(amplification)
    return result


def review_amp(db: sqlite3.Connection, scope: Scope) -> Row:
    prepare_turns(db, scope)
    _prepare_pairs(db)
    rollup = rows(
        db,
        """SELECT c.role,c.caller,c.llm_turn_unit AS llmTurnUnit,count(*) AS sessions,
                  coalesce(sum(t.turns),0) AS llmTurns,
                  sum(t.cache_writes) AS cacheWriteTokens,
                  sum(t.llm_duration) AS llmDurationMs,
                  coalesce(sum(t.compactions),0) AS compactionEvents
           FROM cohort c LEFT JOIN turn_usage t USING(thread_id) WHERE c.t3_thread_id IS NOT NULL
           GROUP BY c.role,c.caller,c.llm_turn_unit ORDER BY sessions DESC,c.role,c.caller,c.llm_turn_unit""",
        scope,
    )
    return {
        "evidenceLevel": "E1",
        "roleRollup": rollup,
        "reviewToMain": _review_amplification(rollup),
        "roleCoverage": rows(
            db,
            """SELECT c.llm_turn_unit AS llmTurnUnit,
                      count(*) FILTER (WHERE parent_id IS NOT NULL) AS delegatedSessions,
                      count(*) FILTER (WHERE parent_id IS NOT NULL AND declared_role IS NOT NULL)
                        AS explicitlyLabeledDelegates,
                      count(*) FILTER (WHERE parent_id IS NOT NULL AND declared_role IS NULL
                                       AND NOT has_review_outcome AND role<>'helper_other') AS titleLabeledDelegates,
                      count(*) FILTER (WHERE has_review_outcome) AS delegatesWithReviewOutcome,
                      count(*) FILTER (WHERE parent_id IS NOT NULL AND declared_role IS NULL
                                       AND role='helper_other') AS unlabeledDelegates,
                      coalesce(sum(t.compactions),0) AS compactionEvents
               FROM cohort c LEFT JOIN turn_usage t USING(thread_id) WHERE c.t3_thread_id IS NOT NULL
               GROUP BY c.llm_turn_unit ORDER BY c.llm_turn_unit""",
            scope,
        ),
        "dyads": rows(
            db,
            """SELECT reviewer_model AS reviewerModel,implementer_model AS implementerModel,
                      llm_turn_unit AS llmTurnUnit,
                      count(*) AS reviewSessions,coalesce(sum(t.turns),0) AS reviewLlmTurns,
                      sum(t.cache_writes) AS reviewCacheWriteTokens
               FROM review_pairs p LEFT JOIN turn_usage t USING(thread_id)
               GROUP BY 1,2,3 ORDER BY reviewSessions DESC,1,2,3 LIMIT :limit""",
            scope,
        ),
        "reviewImpactBasis": "Measured parent and implementation file edits after review completion "
        "through the next review start or the window end.",
        "reviewImpact": _review_impact(db, scope),
    }


def _provenance(db: sqlite3.Connection, scope: Scope) -> None:
    db.execute(
        """CREATE TEMP TABLE cohort_provenance AS
           SELECT c.thread_id,c.harness,c.model,
                  coalesce(nullif(p.expected_instructions_json,'[]'), q.expected_instructions_json,
                           p.expected_instructions_json) AS expected,
                  coalesce(p.delivered_instructions_json,
                           CASE WHEN :source<>'auto' THEN q.delivered_instructions_json END)
                    AS delivered,
                  coalesce(p.skills_available_json,q.skills_available_json) AS available,
                  p.skills_loaded_json AS loaded,
                  CASE WHEN :source<>'auto' THEN q.skills_loaded_json END AS sibling_loaded
           FROM cohort c LEFT JOIN thread_provenance p ON p.thread_id=c.thread_id
           LEFT JOIN thread_provenance q ON q.thread_id=c.sibling_id""",
        scope.params(),
    )


def _project_labels(db: sqlite3.Connection) -> dict[str, str]:
    return dict(
        db.execute(
            """SELECT c.project_key, min(g.repo_key)
               FROM (SELECT DISTINCT project_key,root_hash FROM cohort WHERE project_key IS NOT NULL) c
               JOIN (SELECT DISTINCT repo_key,repo_root_hash FROM git_commits) g
                 ON g.repo_root_hash=c.root_hash
               GROUP BY c.project_key"""
        )
    )


def hotspots(db: sqlite3.Connection, scope: Scope, by: str) -> Row:
    prepare_files(db, scope)
    prepare_signals(db, scope)
    memberships = {
        "file": """SELECT DISTINCT s.span_id,s.mode,f.rel_path AS label,
                          coalesce(c.project_key,c.root_hash,c.thread_id) AS namespace,
                          c.project_key,c.project_name,s.thread_id,s.duration_ms,NULL AS rework_loc
                   FROM signals s JOIN file_events f ON f.span_id=s.file_span_id
                   JOIN cohort c ON c.thread_id=s.thread_id
                   UNION ALL
                   SELECT e.span_id,'within_thread_reedits',e.rel_path,
                          coalesce(c.project_key,c.root_hash,c.thread_id),
                          c.project_key,c.project_name,e.thread_id,e.duration_ms,e.rework_loc
                   FROM hotspot_reedits e JOIN cohort c USING(thread_id)""",
        "skill": """SELECT DISTINCT s.span_id,s.mode,a.skill AS label,'' AS namespace,
                           NULL AS project_key,NULL AS project_name,s.thread_id,s.duration_ms,NULL AS rework_loc
                    FROM signals s JOIN loaded_skills a USING(thread_id)""",
        "project": """SELECT s.span_id,s.mode,coalesce(c.project_key,g.repo,'Unknown project') AS label,
                             coalesce(c.project_key,c.root_hash,'') AS namespace,
                             c.project_key,c.project_name,s.thread_id,s.duration_ms,NULL AS rework_loc
                      FROM signals s JOIN cohort c USING(thread_id) LEFT JOIN (
                        SELECT repo_root_hash,min(repo_key) AS repo FROM git_commits GROUP BY 1
                      ) g ON g.repo_root_hash=c.root_hash""",
        "model": """SELECT s.span_id,s.mode,coalesce(c.model,'Unknown model') AS label,
                           '' AS namespace,NULL AS project_key,NULL AS project_name,
                           s.thread_id,s.duration_ms,NULL AS rework_loc
                    FROM signals s JOIN cohort c USING(thread_id)""",
        "pair": """SELECT DISTINCT s.span_id,s.mode,
                          p.reviewer_model || ' × ' || p.implementer_model AS label,
                          '' AS namespace,NULL AS project_key,NULL AS project_name,
                          s.thread_id,s.duration_ms,NULL AS rework_loc
                   FROM signals s JOIN review_pairs p
                     ON s.thread_id IN (p.thread_id,p.implementer_id)
                   WHERE p.reviewer_model IS NOT NULL AND p.implementer_model IS NOT NULL""",
    }
    if by == "file":
        db.execute(
            f"""CREATE TEMP TABLE hotspot_reedits AS
                SELECT thread_id,span_id,rel_path,duration_ms,
                       CASE WHEN lines_added IS NOT NULL OR lines_deleted IS NOT NULL
                            THEN coalesce(lines_added,0)+coalesce(lines_deleted,0) END AS rework_loc
                FROM (SELECT f.*, {EDIT_NUMBER} AS edit_number
                      FROM file_events f WHERE f.op IN {WRITES})
                WHERE edit_number>1"""
        )
    if by == "pair":
        _prepare_pairs(db)
    if by == "skill":
        _provenance(db, scope)
        db.execute("CREATE TEMP TABLE loaded_skills (thread_id TEXT, skill TEXT)")
        db.executemany(
            "INSERT INTO loaded_skills VALUES (?,?)",
            (
                (thread, skill)
                for thread, first, second in db.execute(
                    "SELECT thread_id,loaded,sibling_loaded FROM cohort_provenance"
                )
                for skill in (collection(first) or set())
                | (collection(second) or set())
            ),
        )
        db.execute("CREATE INDEX loaded_skills_thread ON loaded_skills(thread_id)")
    ranking = rows(
        db,
        f"""WITH membership AS ({memberships[by]}), ranked AS (
            SELECT label,namespace,project_key AS projectKey,min(project_name) AS projectName,
                   count(DISTINCT thread_id) AS frequency,count(*) AS pain,
                   count(DISTINCT thread_id)*count(*) AS score,
                   sum(duration_ms) AS observedRepeatDurationMs,
                   sum(mode='identical_error_retry') AS identicalErrorRetries,
                   sum(mode='duplicate_fetch') AS duplicateFetches,
                   sum(mode='contradicted_done') AS contradictedDone,
                   sum(mode='unverified_done') AS unverifiedDone,
                   sum(mode='within_thread_reedits') AS withinThreadReEdits,
                   sum(rework_loc) AS reworkLoc,min(span_id) AS exampleSpanId
            FROM membership GROUP BY label,namespace
          )
          SELECT label,projectKey,projectName,frequency,pain,score,observedRepeatDurationMs,
                 identicalErrorRetries,duplicateFetches,contradictedDone,unverifiedDone,
                 withinThreadReEdits,reworkLoc,exampleSpanId
          FROM ranked ORDER BY score DESC,pain DESC,reworkLoc DESC,label,namespace LIMIT :limit""",
        scope,
    )
    if by == "project":
        labels = _project_labels(db)
        for row in ranking:
            project = row["projectKey"]
            if isinstance(project, str):
                row["label"] = (
                    row["projectName"]
                    or labels.get(project)
                    or (f"Project {project[:8]}" if len(project) >= 32 else project)
                )
    return {
        "evidenceLevel": "E1",
        "by": by,
        "ranking": ranking,
        "scoreBasis": "Affected threads multiplied by observed symptom events.",
        "verificationCoverage": verification_coverage(db, scope),
        "signalCounts": rows(
            db,
            "SELECT mode,count(*) AS events FROM signals GROUP BY mode"
            + (
                " UNION ALL SELECT 'within_thread_reedits',count(*) FROM hotspot_reedits"
                if by == "file"
                else ""
            )
            + " ORDER BY mode",
            scope,
        ),
    }


def _instruction_delivery(provenance: list[sqlite3.Row]) -> list[Row]:
    totals: Counter[tuple[str, str]] = Counter()
    measured: Counter[tuple[str, str]] = Counter()
    delivered: Counter[tuple[str, str]] = Counter()
    harnesses_with_delivery = set()
    for row in provenance:
        observed = collection(row["delivered"])
        if observed:
            harnesses_with_delivery.add(row["harness"])
        for name in collection(row["expected"]) or ():
            key = row["harness"], name
            totals[key] += 1
            if observed is not None:
                measured[key] += 1
                delivered[key] += name in observed
    return [
        {
            "harness": harness,
            "instruction": name,
            "expectedThreads": totals[harness, name],
            "measuredThreads": measured[harness, name],
            "deliveredThreads": delivered[harness, name],
            "deliveryRate": ratio(delivered[harness, name], measured[harness, name]),
            "mode": "instruction_delivery_gap",
            "causeDomain": "orchestration_tool"
            if harness in harnesses_with_delivery
            and measured[harness, name] > delivered[harness, name]
            else "unattributed",
            "note": "Instruction delivery logging is unverified for this harness in this cohort."
            if harness not in harnesses_with_delivery
            else None,
            "evidenceLevel": "E1",
        }
        for harness, name in sorted(totals)
    ]


def _skill_lift(
    provenance: list[sqlite3.Row], friction: dict[str, int], limit: int
) -> list[Row]:
    groups: dict[tuple[str, str, str | None], Counter[str]] = defaultdict(Counter)
    for row in provenance:
        first, second = collection(row["loaded"]), collection(row["sibling_loaded"])
        if first is None and second is None:
            continue
        loaded = (first or set()) | (second or set())
        count = friction.get(row["thread_id"], 0)
        for skill in (collection(row["available"]) or set()) | loaded:
            totals = groups[skill, row["harness"], row["model"]]
            arm = "loaded" if skill in loaded else "baseline"
            totals[arm] += 1
            totals[f"{arm}_friction"] += count
    comparable: list[Row] = []
    for (skill, harness, model), totals in groups.items():
        loaded, baseline = totals["loaded"], totals["baseline"]
        if not (loaded and baseline):
            continue
        exposed = totals["loaded_friction"] / loaded
        control = totals["baseline_friction"] / baseline
        comparable.append(
            {
                "skill": skill,
                "harness": harness,
                "model": model,
                "loadedThreads": loaded,
                "baselineThreads": baseline,
                "loadedFrictionPerThread": round(exposed, 4),
                "baselineFrictionPerThread": round(control, 4),
                "frictionRateDelta": round(exposed - control, 4),
                "frictionLiftRatio": ratio(exposed, control),
                "causeDomain": "unattributed",
                "evidenceLevel": "E1",
            }
        )

    def order(row: Row) -> tuple[int, str, str, str]:
        loaded, baseline = row["loadedThreads"], row["baselineThreads"]
        assert isinstance(loaded, int) and isinstance(baseline, int)
        return (
            -min(loaded, baseline),
            str(row["skill"]),
            str(row["harness"]),
            str(row["model"]),
        )

    return sorted(comparable, key=order)[:limit]


def attribution(db: sqlite3.Connection, scope: Scope) -> Row:
    prepare_files(db, scope)
    prepare_signals(db, scope)
    _provenance(db, scope)
    provenance = list(db.execute("SELECT * FROM cohort_provenance"))
    friction = dict(
        db.execute("SELECT thread_id,count(*) FROM signals GROUP BY thread_id")
    )
    persistence = rows(
        db,
        """WITH affected AS (
             SELECT c.harness,c.project_key,c.model,s.mode,min(c.project_name) AS projectName,
                    count(DISTINCT s.thread_id) AS affected,
                    count(*) AS events
             FROM signals s JOIN cohort c USING(thread_id) WHERE c.model IS NOT NULL
             GROUP BY c.harness,c.project_key,c.model,s.mode
           ), studied AS (
             SELECT harness,project_key,mode,min(projectName) AS projectName,
                    count(*) AS modelsAffected,sum(events) AS evidenceEvents
             FROM affected GROUP BY harness,project_key,mode
           ), populations AS (
             SELECT harness,project_key,model,count(*) AS n FROM cohort WHERE model IS NOT NULL
             GROUP BY harness,project_key,model
           )
           SELECT a.harness,a.project_key AS project,a.projectName,a.mode,a.modelsAffected,
                  a.modelsAffected>1 AS crossModelPersistence,a.evidenceEvents,
                  (SELECT count(*) FROM populations p WHERE p.harness=a.harness
                     AND p.project_key IS a.project_key) AS modelsObserved,
                  (SELECT json_group_array(json_object(
                       'model',m.model,'affectedThreads',coalesce(f.affected,0),'observedThreads',m.n,
                       'threadRate',round(1.0*coalesce(f.affected,0)/m.n,4)))
                   FROM populations m LEFT JOIN affected f ON f.harness=m.harness
                     AND f.project_key IS m.project_key AND f.model=m.model AND f.mode=a.mode
                   WHERE m.harness=a.harness AND m.project_key IS a.project_key) AS modelRates,
                  'unattributed' AS causeDomain,'E1' AS evidenceLevel
           FROM studied a ORDER BY crossModelPersistence DESC,evidenceEvents DESC,
             a.harness,a.project_key,a.mode LIMIT :limit""",
        scope,
    )
    return {
        "evidenceLevel": "E1",
        "symptoms": rows(
            db,
            """SELECT mode,'unattributed' AS causeDomain,'E1' AS evidenceLevel,
                      count(*) AS events,count(DISTINCT thread_id) AS affectedThreads,
                      min(span_id) AS exampleSpanId
               FROM signals GROUP BY mode ORDER BY events DESC,mode""",
            scope,
        ),
        "instructionDelivery": _instruction_delivery(provenance),
        "skillLoadLift": _skill_lift(provenance, friction, scope.limit),
        "crossModelPersistence": [
            {
                **row,
                # SQLite computes the cohort summaries, the wire publishes arrays.
                "modelRates": _json_array(row["modelRates"]),
            }
            for row in persistence
        ],
    }


def _json_array(raw: object) -> object:
    assert isinstance(raw, str)
    return json.loads(raw)
