import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing
from itertools import batched
from pathlib import Path

from . import _t3_queries as q
from ._store import Store
from ._t3_rows import (
    checkpoint,
    context,
    delegation,
    item,
    provider_thread,
    provider_turn,
    review_outcomes,
    run,
    thread,
)
from ._values import Record, count, digest, iso_text, obj, string

_EVENT_PROJECTIONS = {
    "thread": (q.THREADS.name, "thread"),
    "run": (q.RUNS.name, "run"),
    "run-attempt": ("run_attempts", "runAttempt"),
    "provider-thread": ("provider_threads", "providerThread"),
    "provider-turn": (q.PROVIDER_TURNS.name, "providerTurn"),
    "turn-item": (q.TURN_ITEMS.name, "turnItem"),
    "subagent": (q.SUBAGENTS.name, "subagent"),
    "context-transfer": (q.TRANSFERS.name, "contextTransfer"),
    "context-handoff": (q.HANDOFFS.name, "contextHandoff"),
}


class Reader:
    def __init__(
        self, source: sqlite3.Connection, store: Store, previous: Record, sequence: int
    ):
        self.db = source
        self.store = store
        self.cursors: Record = {}
        self.tables = {
            row[0]
            for row in source.execute(
                "SELECT name FROM sqlite_schema WHERE type='table'"
            )
        }

        pruned = self._metadata_sequence("event-log-pruned-through") or 0
        reconcile = sequence < pruned
        self.previous = {} if reconcile else previous
        self.sequence = max(pruned, self._sequence(sequence))
        self.changed_ids = (
            self._changed_ids(sequence, self.sequence)
            if sequence and not reconcile
            else {}
        )

    def table(self, name: str) -> str | None:
        prefixed = q.PREFIX + name
        if prefixed in self.tables:
            return prefixed
        return name if name in self.tables else None

    def rows(self, projection: q.Projection) -> Iterator[Record]:
        table = self.table(projection.name)
        if table is None:
            return
        if projection is q.PROVIDER_THREADS and not {
            "updated_at",
            "payload_json",
        } <= self.columns(table):
            return

        previous = obj(self.previous.get(projection.name))
        last = string(previous.get("at")) or ""
        seen = obj(previous.get("boundary"))
        since = iso_text(self.store.since) if self.store.since is not None else ""
        boundary: dict[str, Record] = {}
        tip = last
        select, clock = self._query(projection, table)
        sql = f"{select} WHERE {clock} >= ? ORDER BY {clock}"
        params = (max(last, since),)
        for row in self.db.execute(sql, params):
            at, native_id = row["at"], row["native_id"]
            if not isinstance(at, str) or not isinstance(native_id, str):
                continue
            data = dict(row)
            if at > tip:
                tip, boundary = at, {}
            boundary[native_id] = data
            if at != last or seen.get(native_id) != digest(data):
                yield data
        hashes = {native_id: digest(data) for native_id, data in boundary.items()}
        self.cursors[projection.name] = {
            "at": tip,
            "boundary": seen | hashes if tip == last else hashes,
        }

        # Sequence evidence can identify changes to older rows whose projections
        # have no update timestamp or whose time is behind the projection cursor.
        for ids in batched(sorted(self.changed_ids.get(projection.name, ())), 250):
            placeholders = ",".join("?" for _ in ids)
            yield from (
                dict(row)
                for row in self.db.execute(
                    f"{select} WHERE p.{projection.id} IN ({placeholders}) AND {clock} < ?",
                    (*ids, last),
                )
            )

    def columns(self, table: str) -> set[str]:
        return {row[1] for row in self.db.execute(f"PRAGMA table_info({table})")}

    def projects(self) -> tuple[str | None, str | None]:
        table = self.table("projects") or (
            "projection_projects" if "projection_projects" in self.tables else None
        )
        columns = self.columns(table) if table else set()
        label = next((name for name in ("title", "name") if name in columns), None)
        return table, label

    def _query(self, projection: q.Projection, table: str) -> tuple[str, str]:
        fields = projection.fields
        joins = ""
        threads = self.table("threads")
        runs = self.table("runs")
        provider_threads = self.table("provider_threads")
        attempts = self.table("run_attempts")
        if (
            projection
            in (q.TURN_ITEMS, q.PROVIDER_TURNS, q.PROVIDER_THREADS, q.CHECKPOINTS)
            and threads
        ):
            joins += f" LEFT JOIN {threads} t ON t.thread_id=p.thread_id"
            fields += ", t.default_provider AS thread_harness"
        projects, project_label = self.projects()
        if projection is q.THREADS:
            branch = "p.branch" if "branch" in self.columns(table) else q.text("branch")
            fields += f", {branch} AS branch"
        if projects and (
            projection is q.THREADS
            or threads
            and projection in (q.TURN_ITEMS, q.CHECKPOINTS)
        ):
            alias = "p" if projection is q.THREADS else "t"
            joins += f" LEFT JOIN {projects} project ON project.project_id={alias}.project_id"
            fields += ", project.workspace_root"
            if projection is q.THREADS and project_label:
                fields += f", project.{project_label} AS project_name"
        if threads and projection in (q.TURN_ITEMS, q.CHECKPOINTS):
            fields += (
                ", "
                + q.text("worktreePath").replace("p.payload_json", "t.payload_json")
                + " AS worktree_path"
            )
        if projection is q.TURN_ITEMS and runs:
            joins += f" LEFT JOIN {runs} r ON r.run_id=p.run_id"
            fields += ", r.provider AS run_harness"
        if projection in (q.HANDOFFS, q.PROVIDER_TURNS) and provider_threads:
            key = (
                "to_provider_thread_id"
                if projection is q.HANDOFFS
                else "provider_thread_id"
            )
            joins += (
                f" LEFT JOIN {provider_threads} pt ON pt.provider_thread_id=p.{key}"
            )
            fields += (
                ", pt.provider AS provider_harness, pt.thread_id AS provider_thread"
            )
            if projection is q.PROVIDER_TURNS and "payload_json" in self.columns(
                provider_threads
            ):
                fields += (
                    ", "
                    + q.text("nativeThreadRef.nativeId").replace(
                        "p.payload_json", "pt.payload_json"
                    )
                    + " AS native_session_id"
                )
        if projection is q.PROVIDER_TURNS and attempts and runs:
            joins += f" LEFT JOIN {attempts} a ON a.attempt_id=p.run_attempt_id"
            joins += f" LEFT JOIN {runs} r ON r.run_id=a.run_id"
            fields += (
                ", r.provider AS run_harness, "
                + q.text("modelSelection.model").replace(
                    "p.payload_json", "r.payload_json"
                )
                + " AS requested_model"
            )
        clock = projection.clock
        if projection is q.PROVIDER_TURNS:
            # Usage can arrive after start, including before a completion timestamp is set.
            clock = f"max(coalesce({clock}, ''), coalesce({q.text('tokenUsage.updatedAt')}, ''))"
        return (
            f"SELECT p.{projection.id} AS native_id, {clock} AS at, {fields} FROM {table} p{joins}",
            clock,
        )

    def _sequence(self, previous: int) -> int:
        tip = self.db.execute(
            "SELECT max(sequence) FROM orchestration_events WHERE sequence > ?",
            (previous,),
        ).fetchone()[0]
        applied = self._metadata_sequence("thread-projections")
        if tip is not None and applied is not None:
            tip = min(tip, applied)
        return max(previous, count(tip) or 0)

    def _metadata_sequence(self, name: str) -> int | None:
        if q.PREFIX + "metadata" not in self.tables:
            return None
        row = self.db.execute(
            f"SELECT last_sequence FROM {q.PREFIX}metadata WHERE projection_name=?",
            (name,),
        ).fetchone()
        return count(row[0]) if row else None

    def _changed_ids(self, after: int, through: int) -> dict[str, set[str]]:
        columns = {
            row[1] for row in self.db.execute("PRAGMA table_info(orchestration_events)")
        }
        if after >= through or not {"event_type", "payload_json"} <= columns:
            return {}
        kind = "substr(p.event_type, 1, instr(p.event_type, '.') - 1)"
        cases = []
        for event_kind, (_, key) in _EVENT_PROJECTIONS.items():
            paths = [f"{key}.id", f"{key}.{key}Id", f"{key}Id"]
            if event_kind == "run-attempt":
                paths.extend(
                    (
                        "runAttempt.attemptId",
                        "attempt.id",
                        "attempt.attemptId",
                        "attemptId",
                    )
                )
            candidates = ", ".join(q.text(path) for path in (*paths, "id"))
            cases.append(f"WHEN '{event_kind}' THEN coalesce({candidates})")
        native_id = "CASE " + kind + " " + " ".join(cases) + " END"
        hits: dict[str, set[str]] = defaultdict(set)
        for event_kind, value in self.db.execute(
            f"SELECT {kind}, {native_id} FROM orchestration_events p WHERE p.sequence > ? AND p.sequence <= ?",
            (after, through),
        ):
            if value and event_kind in _EVENT_PROJECTIONS:
                hits[_EVENT_PROJECTIONS[event_kind][0]].add(value)

        threads = hits[q.THREADS.name]
        for projection in (q.TURN_ITEMS, q.PROVIDER_TURNS):
            hits[projection.name].update(
                self._related_ids(projection.name, projection.id, "thread_id", threads)
            )

        runs = hits[q.RUNS.name]
        hits[q.TURN_ITEMS.name].update(
            self._related_ids(q.TURN_ITEMS.name, q.TURN_ITEMS.id, "run_id", runs)
        )
        attempts = hits["run_attempts"]
        attempts.update(self._related_ids("run_attempts", "attempt_id", "run_id", runs))
        turns = hits[q.PROVIDER_TURNS.name]
        turns.update(
            self._related_ids(
                q.PROVIDER_TURNS.name, q.PROVIDER_TURNS.id, "run_attempt_id", attempts
            )
        )
        provider_threads = hits["provider_threads"]
        turns.update(
            self._related_ids(
                q.PROVIDER_TURNS.name,
                q.PROVIDER_TURNS.id,
                "provider_thread_id",
                provider_threads,
            )
        )
        hits[q.HANDOFFS.name].update(
            self._related_ids(
                q.HANDOFFS.name,
                q.HANDOFFS.id,
                "to_provider_thread_id",
                provider_threads,
            )
        )
        return hits

    def _related_ids(
        self, name: str, id_column: str, foreign_key: str, changed: set[str]
    ) -> Iterator[str]:
        table = self.table(name)
        if table is None:
            return
        for ids in batched(sorted(changed), 250):
            placeholders = ",".join("?" for _ in ids)
            for (native_id,) in self.db.execute(
                f"SELECT {id_column} FROM {table} WHERE {foreign_key} IN ({placeholders})",
                ids,
            ):
                if isinstance(native_id, str):
                    yield native_id


def collect(store: Store, path: Path, previous: Record) -> Record:
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")
        reader = Reader(
            source,
            store,
            obj(previous.get("tables")),
            count(previous.get("sequence")) or 0,
        )
        if reader.table("threads") is None:
            raise ValueError("T3 thread projection is missing")
        for projection, write in (
            (q.THREADS, thread),
            (q.RUNS, run),
            (q.PROVIDER_THREADS, provider_thread),
            (q.PROVIDER_TURNS, provider_turn),
            (q.TURN_ITEMS, item),
            (q.CHECKPOINTS, checkpoint),
            (q.SUBAGENTS, delegation),
        ):
            for row in reader.rows(projection):
                write(store, row)
        for projection in (q.TRANSFERS, q.HANDOFFS):
            for row in reader.rows(projection):
                context(store, row, handoff=projection is q.HANDOFFS)
        projects, label = reader.projects()
        if projects and label:
            # Project renames can arrive without a thread projection update.
            store.db.executemany(
                "UPDATE threads SET project_name=? WHERE project_key=? AND source_id=? AND project_name IS NOT ?",
                (
                    (name, key, store.source_id, name)
                    for key, name in source.execute(
                        f"SELECT project_id,nullif({label},'') FROM {projects}"
                    )
                ),
            )
        if messages := reader.table("messages"):
            review_outcomes(store, source, messages)
        return {"sequence": reader.sequence, "tables": reader.cursors}
