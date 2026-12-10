import os
import re
import tempfile
from bisect import bisect_left
from collections import defaultdict, deque
from collections.abc import Iterator
from dataclasses import replace
from difflib import SequenceMatcher
from pathlib import Path

from . import _values as v
from ._antigravity_steps import step_telemetry
from ._extract import (
    ResultFields,
    normalize_error_hash,
    result_exit_code,
)
from ._files import redact_path, signature, walk
from ._jsonl import transcript_records
from ._store import Span, Store
from ._values import Record

_SNAPSHOT_VERSION = 5

_HARNESS = "antigravity"
_ORIGINS = {"MODEL": "llm", "USER_EXPLICIT": "user"}
_TOKENS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cacheReadTokens": "cache_read_tokens",
}


class _IncompleteTranscript(Exception):
    pass


def _safe_record(record: Record) -> Record:
    return v.populated(
        {
            "step": v.count(record.get("step_index")),
            "at": v.iso_ms(record.get("created_at")),
            "origin": v.string(record.get("source")),
            "type": v.string(record.get("type")),
            "status": v.string(record.get("status")),
            "model": v.string(record.get("model")),
            "tokens": v.usage(record, _TOKENS),
            "tools": [
                v.string(v.obj(item).get("name"))
                for item in v.array(record.get("tool_calls"))
            ],
            "error": record.get("error") is not None,
            "errorCode": v.count(record.get("error_code")),
            "exitCode": v.count(record.get("exit_code")),
        }
    )


def _transcript_id(root: Path, path: Path) -> str:
    relative = path.relative_to(root)
    parts = relative.parts
    for index, part in enumerate(parts):
        if part == ".system_generated":
            return parts[index - 1] if index else relative.parent.as_posix()
    return relative.parent.as_posix()


def _sync(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _publish(path: Path, snapshot: Record) -> None:
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(v.encode(snapshot))
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, path)
            _sync(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def _load_archive(archive: Path) -> Record:
    snapshot = v.read_object(archive.read_bytes())
    changed = False
    for row in v.obj(snapshot.get("records")).values():
        for tool in v.array(v.obj(row).get("toolTelemetry")):
            for fields in _tool_files(v.obj(tool)):
                if (path := v.string(fields[0])) and (
                    safe := redact_path(path)
                ) != path:
                    fields[0] = safe
                    changed = True
    if changed:
        _publish(archive, snapshot)
    return snapshot


def _anchor(row: Record) -> str:
    return v.digest([row.get(key) for key in ("step", "at", "origin", "type")])


def _contents(row: Record) -> str:
    return v.encode(
        {field: value for field, value in row.items() if field != "legacyId"}
    )


def _align(
    prior: Record, prior_live: list[str] | None, observed: list[Record]
) -> dict[int, str]:
    if prior_live is None:
        # Legacy snapshots have no live order. Recover exact matches only.
        identical: dict[str, deque[str]] = defaultdict(deque)
        for key in sorted(prior, key=lambda key: (len(key), key)):
            identical[_contents(v.obj(prior[key]))].append(key)
        return {
            index: matches.popleft()
            for index, row in enumerate(observed)
            if (matches := identical.get(v.encode(row)))
        }

    keys = [key for key in prior_live if key in prior]
    previous = [v.obj(prior[key]) for key in keys]
    positions: dict[str, list[int]] = defaultdict(list)
    for index, row in enumerate(previous):
        positions[_anchor(row)].append(index)

    exact = SequenceMatcher(
        a=[_contents(row) for row in previous],
        b=[v.encode(row) for row in observed],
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
        legacy_id = v.obj(prior.get(key)).get("legacyId")
        archived[key] = row | {"legacyId": legacy_id} if legacy_id else row
        live_keys.append(key)
    return archived, live_keys


def _snapshot(
    paths: list[Path], stamp: list[list[int]], thread: str, existing: Record
) -> Record:
    observed = [
        row
        for path, part in zip(paths, stamp, strict=True)
        for row in _read_snapshot(path, part)
    ]
    prior_records = v.obj(existing.get("records"))
    prior_live = v.strings(existing.get("liveKeys"))
    known_order = prior_live if "liveKeys" in existing else None
    archived, live_keys = _reconcile(prior_records, known_order, observed)
    # A writer can pause at a line boundary while rewriting the transcript.
    if live_keys == prior_live[: len(live_keys)]:
        live_keys = prior_live
    return {
        "stamp": stamp,
        "version": _SNAPSHOT_VERSION,
        "thread": thread,
        "records": archived,
        "liveKeys": live_keys,
    }


def _read_snapshot(path: Path, stamp: list[int]) -> list[Record]:
    rows = []
    system = next((p for p in path.parents if p.name == ".system_generated"), None)
    with path.open("rb") as stream:
        for record in transcript_records(stream, stamp[2]):
            row = _safe_record(record)
            if "at" not in row:
                continue
            step = v.count(row.get("step"))
            sidecar = (
                system / "steps" / str(step) / "output.txt"
                if system and step is not None
                else None
            )
            rows.append(row | step_telemetry(record, sidecar))
    if signature(path) != stamp:
        raise _IncompleteTranscript
    return rows


def _transcripts(root: Path) -> dict[Path, list[Path]]:
    full: dict[Path, list[Path]] = defaultdict(list)
    compact: dict[Path, list[Path]] = defaultdict(list)
    legacy = {}
    for path in walk(root):
        if path.name == "transcript_full.jsonl":
            legacy[path] = [path]
            continue
        chunks = path.parent.parent
        if path.suffix != ".jsonl" or (chunks.name, chunks.parent.name) != (
            "chunks",
            "logs",
        ):
            continue
        layout = path.parent.name
        if layout in {"transcript", "transcript_full"}:
            group = full if layout == "transcript_full" else compact
            group[chunks.parent / "transcript_full.jsonl"].append(path)
    # Preserve one archive identity and ranking across export layouts.
    return compact | legacy | full


def _archive_stamp(path: Path) -> list[int]:
    stat = path.stat()
    return [stat.st_mtime_ns, stat.st_size]


def collect(
    store: Store, root: Path, directory: Path, previous: Record, *, replay: bool
) -> Record:
    archives = (
        directory / "archives" / "antigravity" / v.digest([store.source_id, str(root)])
    )
    archives.mkdir(parents=True, exist_ok=True)
    for parent in (directory, directory / "archives", archives.parent):
        _sync(parent)
    live = (
        {
            v.digest(path.relative_to(root).as_posix()): (path, sorted(parts))
            for path, parts in _transcripts(root).items()
        }
        if root.exists()
        else {}
    )
    current: Record = {}
    archived_keys = {archive.stem for archive in archives.glob("*.json")}
    if not root.exists() and not archived_keys:
        raise FileNotFoundError(root)
    for key in sorted(archived_keys | live.keys()):
        archive = archives / f"{key}.json"
        saved = v.obj(previous.get(key))
        stamp = [signature(part) for part in live[key][1]] if key in live else None
        archive_stamp = _archive_stamp(archive) if key in archived_keys else None
        unchanged = (
            archive_stamp is not None and saved.get("archiveStamp") == archive_stamp
        )
        if (
            not replay
            and unchanged
            and (
                stamp is None
                or (
                    saved.get("stamp") == stamp
                    and saved.get("snapshotVersion") == _SNAPSHOT_VERSION
                )
            )
        ):
            current[key] = saved
            continue
        existing = _load_archive(archive) if archive_stamp is not None else {}
        snapshot = existing
        if stamp is not None:
            path, parts = live[key]
            thread = f"{store.source_id}:{_transcript_id(root, path)}"
            if (
                replay
                or stamp != existing.get("stamp")
                or existing.get("version") != _SNAPSHOT_VERSION
            ):
                try:
                    snapshot = _snapshot(parts, stamp, thread, existing)
                except _IncompleteTranscript:
                    # Keep the committed cursor while a writer is replacing the live log.
                    if existing and (replay or not unchanged):
                        _emit(store, key, existing)
                    if key in previous:
                        current[key] = saved
                    continue
                _publish(archive, snapshot)
        emitted = snapshot
        if not replay and unchanged and snapshot is not existing:
            prior = v.obj(existing.get("records"))
            updates = {
                k: row
                for k, row in v.obj(snapshot["records"]).items()
                if prior.get(k) != row
            }
            emitted = snapshot | {"records": updates}
        _emit(store, key, emitted)
        current[key] = {
            "stamp": snapshot.get("stamp"),
            "snapshotVersion": snapshot.get("version"),
            "archiveStamp": _archive_stamp(archive),
        }
    return current


def _emit(store: Store, key: str, snapshot: Record) -> None:
    thread = v.string(snapshot.get("thread"))
    if thread is None:
        raise ValueError(f"Invalid Antigravity snapshot: {key}")
    times: list[int] = []
    repositories: list[tuple[int, str]] = []
    for record_id, value in v.obj(snapshot.get("records")).items():
        row = v.obj(value)
        at = v.count(row.get("at"))
        if at is None or not store.includes(at):
            continue
        times.append(at)
        if (key_hash := v.string(row.get("repoKey"))) and re.fullmatch(
            r"[a-f0-9]{64}", key_hash
        ):
            repositories.append((at, key_hash))
        native_id = v.string(row.get("legacyId")) or record_id
        span_id = v.digest([store.source_id, key, native_id])
        kind = _ORIGINS.get(v.string(row.get("origin")) or "", "system")
        base = Span(span_id, thread, _HARNESS, kind, at)
        _emit_step(store, row, base)
    if times:
        first_at = min(times)
        native = thread.removeprefix(f"{store.source_id}:")
        repository = min(repositories)[1] if repositories else None
        store.thread(
            thread,
            _HARNESS,
            first_at,
            first_at,
            native_session_id=native,
            repo_key=repository,
        )


def _emit_step(store: Store, row: Record, base: Span) -> None:
    thread, at, span_id = base.thread_id, base.started_ms, base.id
    code = result_exit_code(None, row.get("exitCode"))
    error = v.string(row.get("errorHash"))
    status = v.string(row.get("status"))
    if error is None and (row.get("error") or status == "ERROR"):
        error = normalize_error_hash(None, code)
    tokens = v.obj(row.get("tokens")).copy()
    context_total = None
    if base.kind == "llm" and row.get("type") == "PLANNER_RESPONSE":
        fresh = v.count(tokens.get("inputTokens"))
        cached = v.count(tokens.get("cacheReadTokens"))
        if fresh is not None or cached is not None:
            context_total = (fresh or 0) + (cached or 0)
        tokens["inputIncludesCache"] = False
    result = _result_fields(v.obj(row.get("result")))
    store.span(
        replace(
            base,
            executed_model=v.string(row.get("model")),
            tokens=tokens,
            context_total_tokens=context_total,
            error_hash=error,
            exit_code=code,
            **result,
        )
    )
    replaced = store.db.execute(
        """DELETE FROM spans WHERE thread_id=? AND started_at_ms=?
           AND parent_span_id=? AND kind='tool' AND source_id=? RETURNING span_id""",
        (thread, at, span_id, store.source_id),
    ).fetchall()
    store.db.executemany("DELETE FROM span_file_ops WHERE span_id=?", replaced)
    tools = v.array(row.get("toolTelemetry"))
    names = v.array(row.get("tools"))
    for index, name in enumerate(names):
        tool_id = v.digest([span_id, index])
        tool = v.obj(tools[index]) if index < len(tools) else {}
        verify = tool.get("verify") is True
        tool_span = replace(
            base,
            id=tool_id,
            kind="tool",
            parent_id=span_id,
            is_verify=verify,
            exit_code=code if verify and len(names) == 1 else None,
            tool_name=v.string(name),
        )
        store.span(tool_span)
        _emit_tool(store, tool_span, tool)


def _result_fields(row: Record) -> ResultFields:
    chars = v.count(row.get("result_chars"))
    tokens = v.count(row.get("result_tokens_est"))
    hashed = v.string(row.get("result_hash"))
    if chars is None or tokens is None or not hashed:
        return {}
    return {
        "result_chars": chars,
        "result_tokens_est": tokens,
        "result_hash": hashed,
    }


def _tool_files(tool: Record) -> Iterator[list[object]]:
    for value in v.array(tool.get("files")):
        fields = v.array(value)
        if len(fields) == 3:
            yield fields


def _emit_tool(store: Store, span: Span, tool: Record) -> None:
    thread, at = span.thread_id, span.started_ms
    if tool.get("worktree") is True:
        store.thread(thread, _HARNESS, at, at, worktree_trigger="git_worktree_add")
    for raw_path, raw_op, raw_stats in _tool_files(tool):
        path, op = v.string(raw_path), v.string(raw_op)
        if not path or not op:
            continue
        stats = v.array(raw_stats)
        counts = (
            (v.count(stats[0]), v.count(stats[1]), v.string(stats[2]))
            if len(stats) == 3
            else None
        )
        store.file_op(span.id, thread, path, op, stats=counts)
