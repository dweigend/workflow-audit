import sqlite3
from collections import defaultdict
from collections.abc import Iterator
from contextlib import closing
from itertools import batched
from pathlib import Path

from . import _t3_queries as q
from ._store import Store
from ._t3_rows import context, delegation, item, provider_turn, run, thread
from ._values import Record, count, digest, iso_text, obj, string

_EVENT_PROJECTIONS = {
    "thread": (q.THREADS, "thread"),
    "run": (q.RUNS, "run"),
    "provider-turn": (q.PROVIDER_TURNS, "providerTurn"),
    "turn-item": (q.TURN_ITEMS, "turnItem"),
    "subagent": (q.SUBAGENTS, "subagent"),
    "context-transfer": (q.TRANSFERS, "contextTransfer"),
    "context-handoff": (q.HANDOFFS, "contextHandoff"),
}


class Reader:
    def __init__(
        self, source: sqlite3.Connection, store: Store, previous: Record, sequence: int
    ):
        self.db = source
        self.store = store
        self.previous = previous
        self.cursors: Record = {}
        self.tables = {
            row[0]
            for row in source.execute(
                "SELECT name FROM sqlite_schema WHERE type='table'"
            )
        }

        self.sequence = self._sequence(sequence)
        self.changed_ids = (
            self._changed_ids(sequence, self.sequence) if sequence else {}
        )

    def rows(self, projection: q.Projection) -> Iterator[Record]:
        table = q.PREFIX + projection.name
        if table not in self.tables:
            return

        previous = obj(self.previous.get(projection.name))
        last = string(previous.get("at")) or ""
        seen = obj(previous.get("boundary"))
        since = iso_text(self.store.since) if self.store.since is not None else ""
        boundary = seen.copy()
        tip = last
        select, clock = self._query(projection)
        sql = f"{select} WHERE {clock} >= ? ORDER BY {clock}"
        params = (max(last, since),)
        for row in self.db.execute(sql, params):
            at, native_id = row["at"], row["native_id"]
            if not isinstance(at, str) or not isinstance(native_id, str):
                continue
            data = dict(row)
            fingerprint = digest(data)
            if at > tip:
                tip, boundary = at, {}
            boundary[native_id] = fingerprint
            if at != last or seen.get(native_id) != fingerprint:
                yield data
        self.cursors[projection.name] = {"at": tip, "boundary": boundary}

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

    def _query(self, projection: q.Projection) -> tuple[str, str]:
        table = q.PREFIX + projection.name
        fields = projection.fields
        joins = ""
        if (
            projection in (q.TURN_ITEMS, q.PROVIDER_TURNS)
            and q.PREFIX + "threads" in self.tables
        ):
            joins += f" LEFT JOIN {q.PREFIX}threads t ON t.thread_id=p.thread_id"
            fields += ", t.default_provider AS thread_harness"
        if projection is q.TURN_ITEMS and q.PREFIX + "runs" in self.tables:
            joins += f" LEFT JOIN {q.PREFIX}runs r ON r.run_id=p.run_id"
            fields += ", r.provider AS run_harness"
        if (
            projection in (q.HANDOFFS, q.PROVIDER_TURNS)
            and "provider_threads" in self.tables
        ):
            key = (
                "to_provider_thread_id"
                if projection is q.HANDOFFS
                else "provider_thread_id"
            )
            joins += f" LEFT JOIN provider_threads pt ON pt.provider_thread_id=p.{key}"
            fields += (
                ", pt.provider AS provider_harness, pt.thread_id AS provider_thread"
            )
        if (
            projection is q.PROVIDER_TURNS
            and {"run_attempts", q.PREFIX + "runs"} <= self.tables
        ):
            joins += " LEFT JOIN run_attempts a ON a.attempt_id=p.run_attempt_id"
            joins += f" LEFT JOIN {q.PREFIX}runs r ON r.run_id=a.run_id"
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
        if q.PREFIX + "metadata" in self.tables and tip is not None:
            projection = self.db.execute(
                f"SELECT last_sequence FROM {q.PREFIX}metadata WHERE projection_name=?",
                ("thread-projections",),
            ).fetchone()
            if projection and (applied := count(projection[0])) is not None:
                tip = min(tip, applied)
        return max(previous, count(tip) or 0)

    def _changed_ids(self, after: int, through: int) -> dict[str, set[str]]:
        columns = {
            row[1] for row in self.db.execute("PRAGMA table_info(orchestration_events)")
        }
        if after >= through or not {"event_type", "payload_json"} <= columns:
            return {}
        kind = "substr(p.event_type, 1, instr(p.event_type, '.') - 1)"
        cases = []
        for event_kind, (_, key) in _EVENT_PROJECTIONS.items():
            paths = [f"{key}.id", f"{key}.{key}Id", f"{key}Id", "id"]
            candidates = ", ".join(q.text(path) for path in paths)
            cases.append(f"WHEN '{event_kind}' THEN coalesce({candidates})")
        native_id = "CASE " + kind + " " + " ".join(cases) + " END"
        hits: dict[str, set[str]] = defaultdict(set)
        for event_kind, value in self.db.execute(
            f"SELECT {kind}, {native_id} FROM orchestration_events p WHERE p.sequence > ? AND p.sequence <= ?",
            (after, through),
        ):
            if value and event_kind in _EVENT_PROJECTIONS:
                hits[_EVENT_PROJECTIONS[event_kind][0].name].add(value)
        return hits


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
        if q.PREFIX + "threads" not in reader.tables:
            raise ValueError("T3 thread projection is missing")
        for projection, write in (
            (q.THREADS, thread),
            (q.RUNS, run),
            (q.PROVIDER_TURNS, provider_turn),
            (q.TURN_ITEMS, item),
            (q.SUBAGENTS, delegation),
        ):
            for row in reader.rows(projection):
                write(store, row)
        for projection in (q.TRANSFERS, q.HANDOFFS):
            for row in reader.rows(projection):
                context(store, row, handoff=projection is q.HANDOFFS)
        return {"sequence": reader.sequence, "tables": reader.cursors}
