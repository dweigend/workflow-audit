import os
import tempfile
from bisect import bisect_left
from collections import defaultdict, deque
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath

from ._antigravity_steps import step_telemetry
from ._extract import ResultFields, normalize_error_hash, result_exit_code
from ._files import lines, signature, walk
from ._store import Span, Store
from ._values import (
    Record,
    array,
    count,
    digest,
    encode,
    iso_ms,
    obj,
    populated,
    read_object,
    string,
    usage,
)

_SNAPSHOT_VERSION = 3

_TOKENS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cacheReadTokens": "cache_read_tokens",
}


class _IncompleteTranscript(Exception):
    pass


def _safe_record(record: Record) -> Record:
    return populated(
        {
            "step": count(record.get("step_index")),
            "at": iso_ms(record.get("created_at")),
            "origin": string(record.get("source")),
            "type": string(record.get("type")),
            "status": string(record.get("status")),
            "model": string(record.get("model")),
            "tokens": usage(record, _TOKENS),
            "tools": [
                string(obj(item).get("name"))
                for item in array(record.get("tool_calls"))
            ],
            "error": record.get("error") is not None,
            "errorCode": count(record.get("error_code")),
            "exitCode": count(record.get("exit_code")),
        }
    )


def _transcript_id(root: Path, path: Path) -> str:
    relative = path.relative_to(root)
    parts = relative.parts
    if ".system_generated" in parts:
        index = parts.index(".system_generated")
        if index:
            return parts[index - 1]
    return relative.parent.as_posix()


def _sync(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(path: Path, snapshot: Record) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(encode(snapshot))
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, path)
            _sync(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def _anchor(row: Record) -> str:
    return digest([row.get(key) for key in ("step", "at", "origin", "type")])


def _contents(row: Record) -> str:
    return encode({field: value for field, value in row.items() if field != "legacyId"})


def _align(
    prior: Record, prior_live: list[str] | None, observed: list[Record]
) -> dict[int, str]:
    if prior_live is None:
        # Legacy snapshots have no live order. Recover exact matches only.
        identical: dict[str, deque[str]] = defaultdict(deque)
        for key in sorted(prior, key=lambda key: (len(key), key)):
            identical[_contents(obj(prior[key]))].append(key)
        return {
            index: matches.popleft()
            for index, row in enumerate(observed)
            if (matches := identical.get(encode(row)))
        }

    keys = [key for key in prior_live if key in prior]
    previous = [obj(prior[key]) for key in keys]
    positions: dict[str, list[int]] = defaultdict(list)
    for index, row in enumerate(previous):
        positions[_anchor(row)].append(index)

    exact = SequenceMatcher(
        a=[_contents(row) for row in previous],
        b=[encode(row) for row in observed],
        autojunk=False,
    )
    assigned: dict[int, str] = {}
    old_start = new_start = 0
    for old_end, new_end, size in exact.get_matching_blocks():
        for index in range(new_start, new_end):
            candidates = positions[_anchor(observed[index])]
            offset = bisect_left(candidates, old_start)
            if offset < len(candidates) and candidates[offset] < old_end:
                old_start = candidates[offset] + 1
                assigned[index] = keys[old_start - 1]
        for offset in range(size):
            assigned[new_end + offset] = keys[old_end + offset]
        old_start, new_start = old_end + size, new_end + size
    return assigned


def _reconcile(
    prior: Record, prior_live: list[str] | None, observed: list[Record]
) -> tuple[Record, list[str]]:
    archived = prior.copy()
    assigned = _align(prior, prior_live, observed)
    live_keys: list[str] = []
    occurrences: dict[str, int] = defaultdict(int)
    for index, row in enumerate(observed):
        key = assigned.get(index)
        if key is None:
            anchor = _anchor(row)
            occurrences[anchor] += 1
            key = f"{anchor}:{occurrences[anchor]}"
            while key in archived:
                occurrences[anchor] += 1
                key = f"{anchor}:{occurrences[anchor]}"
        legacy_id = obj(prior.get(key)).get("legacyId")
        archived[key] = row | {"legacyId": legacy_id} if legacy_id else row
        live_keys.append(key)
    return archived, live_keys


def _snapshot(
    paths: list[Path],
    archive: Path,
    thread: str,
    stamp: list[list[int]],
    committed: object,
    expected: tuple[str, ...],
) -> Record | None:
    existing = read_object(archive.read_bytes()) if archive.is_file() else {}
    if (
        committed is not None
        and existing.get("stamp") == stamp
        and existing.get("version") == _SNAPSHOT_VERSION
        and existing.get("expectedHash") == digest(expected)
    ):
        return None if stamp == committed else existing
    observed = [
        row
        for path, part in zip(paths, stamp, strict=True)
        for row in _read_snapshot(path, part, expected)
    ]
    prior_records = obj(existing.get("records"))
    prior_live = [
        key for key in array(existing.get("liveKeys")) if isinstance(key, str)
    ]
    archived, live_keys = _reconcile(
        prior_records, prior_live if "liveKeys" in existing else None, observed
    )
    # A writer can pause at a line boundary while rewriting the transcript.
    if len(live_keys) < len(prior_live) and live_keys == prior_live[: len(live_keys)]:
        live_keys = prior_live
    snapshot = {
        "stamp": stamp,
        "version": _SNAPSHOT_VERSION,
        "expectedHash": digest(expected),
        "thread": thread,
        "records": archived,
        "liveKeys": live_keys,
    }
    _publish(archive, snapshot)
    if existing and existing.get("stamp") == committed:
        snapshot["records"] = {
            key: row for key, row in archived.items() if prior_records.get(key) != row
        }
    return snapshot


def _read_snapshot(
    path: Path, stamp: list[int], expected: tuple[str, ...]
) -> list[Record]:
    rows: list[Record] = []
    system = next((p for p in path.parents if p.name == ".system_generated"), None)
    with path.open("rb") as stream:
        for raw in lines(stream, remaining=stamp[2], include_tail=True):
            if not raw.strip():
                continue
            try:
                record = read_object(raw, strict=True)
            except ValueError:
                # A stable chunk can end in a partial record. Archive its
                # complete rows and reconsider the tail when the stamp changes.
                continue
            row = _safe_record(record)
            step = count(row.get("step"))
            sidecar = (
                system / "steps" / str(step) / "output.txt"
                if system and step is not None
                else None
            )
            if "at" in row:
                rows.append(row | step_telemetry(record, sidecar, expected))
    if signature(path) != stamp:
        raise _IncompleteTranscript
    return rows


def _transcripts(root: Path) -> dict[Path, list[Path]]:
    full: dict[Path, list[Path]] = defaultdict(list)
    compact: dict[Path, list[Path]] = defaultdict(list)
    legacy: dict[Path, list[Path]] = {}
    for path in walk(root):
        if path.name == "transcript_full.jsonl":
            legacy[path] = [path]
        elif path.suffix == ".jsonl" and path.parent.name in {
            "transcript",
            "transcript_full",
        }:
            chunks = path.parent.parent
            if chunks.name == "chunks" and chunks.parent.name == "logs":
                key = chunks.parent / "transcript_full.jsonl"
                (full if path.parent.name == "transcript_full" else compact)[
                    key
                ].append(path)
    # One export per conversation. Keep the legacy archive identity across layouts.
    return compact | legacy | full


def _archive_stamp(path: Path) -> list[int]:
    stat = path.stat()
    return [stat.st_mtime_ns, stat.st_size]


def collect(
    store: Store, root: Path, directory: Path, previous: Record, *, replay: bool
) -> Record:
    archives = (
        directory / "archives" / "antigravity" / digest([store.source_id, str(root)])
    )
    archives.mkdir(parents=True, exist_ok=True)
    for parent in (directory, directory / "archives", archives.parent):
        _sync(parent)
    current: Record = {}
    deferred: set[str] = set()
    if root.exists():
        recognized = tuple(
            sorted(
                set(store.instructions.get("antigravity", ()))
                | set(store.on_demand_instructions.get("antigravity", ()))
            )
        )
        for path, parts in sorted(_transcripts(root).items()):
            key = digest(path.relative_to(root).as_posix())
            archive = archives / f"{key}.json"
            parts = sorted(parts)
            stamp = [signature(part) for part in parts]
            saved = previous.get(key)
            cursor = obj(saved)
            committed = cursor.get("stamp", saved)
            if (
                not replay
                and cursor.get("snapshotVersion") == _SNAPSHOT_VERSION
                and committed == stamp
                and cursor.get("expectedHash") == digest(recognized)
                and "archiveStamp" in cursor
            ):
                current[key] = cursor
                continue
            native_session_id = _transcript_id(root, path)
            thread = f"{store.source_id}:{native_session_id}"
            try:
                snapshot = _snapshot(
                    parts,
                    archive,
                    thread,
                    stamp,
                    None if replay else committed,
                    recognized,
                )
            except _IncompleteTranscript:
                deferred.add(key)
                if key in previous:
                    current[key] = saved
                continue
            if snapshot is not None:
                _emit(store, key, snapshot, native_session_id)
            current[key] = {
                "stamp": stamp,
                "snapshotVersion": _SNAPSHOT_VERSION,
                "expectedHash": digest(recognized),
                "archiveStamp": _archive_stamp(archive),
            }
    for archive in sorted(archives.glob("*.json")):
        key = archive.stem
        if key in current and key not in deferred:
            continue
        archive_stamp = _archive_stamp(archive)
        cursor = obj(previous.get(key))
        if not replay and cursor.get("archiveStamp") == archive_stamp:
            current[key] = cursor
            continue
        snapshot = read_object(archive.read_bytes())
        _emit(store, key, snapshot)
        if key in deferred:
            continue
        cursor = {"stamp": snapshot.get("stamp"), "archiveStamp": archive_stamp}
        if "liveKeys" in snapshot:
            cursor["snapshotVersion"] = _SNAPSHOT_VERSION
        current[key] = cursor
    if not current and not root.exists():
        raise FileNotFoundError(root)
    return current


def _emit(
    store: Store, key: str, snapshot: Record, native_session_id: str | None = None
) -> None:
    thread = string(snapshot.get("thread"))
    if thread is None:
        raise ValueError(f"Invalid Antigravity snapshot: {key}")
    native_session_id = native_session_id or thread.removeprefix(f"{store.source_id}:")
    first_at = None
    for native_id, value in obj(snapshot.get("records")).items():
        row = obj(value)
        at = count(row.get("at"))
        if at is None or not store.includes(at):
            continue
        first_at = at if first_at is None else min(first_at, at)
        origin = row.get("origin")
        kind = {"MODEL": "llm", "USER_EXPLICIT": "user"}.get(
            string(origin) or "", "system"
        )
        native_id = string(row.get("legacyId")) or native_id
        span_id = digest([store.source_id, key, native_id])
        locator = f"antigravity:{key}:{native_id}"
        code = result_exit_code(None, row.get("exitCode"))
        error = string(row.get("errorHash"))
        if error is None and (row.get("error") or row.get("status") == "ERROR"):
            error = normalize_error_hash(None, code)
        if "system" in row:
            store.provenance(
                thread,
                "antigravity",
                system=string(row.get("system")),
                delivered=[
                    entry
                    for entry in array(row.get("delivered"))
                    if isinstance(entry, str)
                ],
            )
        result: ResultFields = {}
        telemetry = obj(row.get("result"))
        chars, tokens = (
            count(telemetry.get("result_chars")),
            count(telemetry.get("result_tokens_est")),
        )
        result_hash, representation = (
            string(telemetry.get("result_hash")),
            string(telemetry.get("result_repr")),
        )
        if chars is not None and tokens is not None and result_hash and representation:
            result = {
                "result_chars": chars,
                "result_tokens_est": tokens,
                "result_hash": result_hash,
                "result_repr": representation,
            }
        tokens = obj(row.get("tokens")).copy()
        context_total = None
        if kind == "llm" and row.get("type") == "PLANNER_RESPONSE":
            fresh = count(tokens.get("inputTokens"))
            cached = count(tokens.get("cacheReadTokens"))
            if fresh is not None or cached is not None:
                context_total = (fresh or 0) + (cached or 0)
            tokens["inputIncludesCache"] = False
        store.span(
            Span(
                span_id,
                thread,
                "antigravity",
                kind,
                at,
                locator,
                executed_model=string(row.get("model")),
                tokens=tokens,
                context_total_tokens=context_total,
                error_hash=error,
                exit_code=code,
                **result,
            )
        )
        store.db.execute(
            """DELETE FROM span_file_ops WHERE span_id IN (
                 SELECT span_id FROM spans WHERE thread_id=? AND started_at_ms=?
                 AND parent_span_id=? AND kind='tool' AND source_id=?
               )""",
            (thread, at, span_id, store.source_id),
        )
        store.db.execute(
            """DELETE FROM spans WHERE thread_id=? AND started_at_ms=?
               AND parent_span_id=? AND kind='tool' AND source_id=?""",
            (thread, at, span_id, store.source_id),
        )
        tool_telemetry = array(row.get("toolTelemetry"))
        for index, tool_name in enumerate(array(row.get("tools"))):
            tool_id = digest([span_id, index])
            store.span(
                Span(
                    tool_id,
                    thread,
                    "antigravity",
                    "tool",
                    at,
                    f"{locator}:{index}",
                    parent_id=span_id,
                    tool_name=string(tool_name),
                )
            )

            if index < len(tool_telemetry):
                _emit_tool(
                    store,
                    thread,
                    tool_id,
                    at,
                    obj(tool_telemetry[index]),
                    failed=bool(row.get("error"))
                    or row.get("status") in {"ERROR", "CANCELED", "RUNNING"}
                    or code not in (0, None),
                )
    if first_at is not None:
        store.thread(
            thread,
            "antigravity",
            first_at,
            first_at,
            native_session_id=native_session_id,
        )


def _emit_tool(
    store: Store, thread: str, span_id: str, at: int, tool: Record, *, failed: bool
) -> None:
    if tool.get("worktree") is True:
        store.thread(thread, "antigravity", at, at, worktree_trigger="git_worktree_add")
    for value in array(tool.get("files")):
        fields = array(value)
        if len(fields) != 3:
            continue
        path, op = string(fields[0]), string(fields[1])
        stats = array(fields[2])
        if path and op:
            store.file_op(
                span_id,
                thread,
                path,
                op,
                stats=(count(stats[0]), count(stats[1]), string(stats[2]))
                if len(stats) == 3
                else None,
            )
            parts = PurePosixPath(path).parts
            if (
                op == "read"
                and not failed
                and len(parts) >= 2
                and parts[-1] == "SKILL.md"
            ):
                store.provenance(thread, "antigravity", loaded=[parts[-2]])
