import os
import re
import tempfile
from bisect import bisect_left
from collections import defaultdict, deque
from collections.abc import Iterator
from dataclasses import replace
from difflib import SequenceMatcher
from pathlib import Path, PurePosixPath

from ._antigravity_steps import step_telemetry
from ._extract import (
    ResultFields,
    classify_verify_kind,
    normalize_error_hash,
    result_exit_code,
)
from ._files import redact_path, signature, walk
from ._jsonl import transcript_records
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
    strings,
    usage,
)

_SNAPSHOT_VERSION = 4

_HARNESS = "antigravity"
_ORIGINS = {"MODEL": "llm", "USER_EXPLICIT": "user"}
_FAILED = {"ERROR", "CANCELED", "RUNNING"}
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
            handle.write(encode(snapshot))
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, path)
            _sync(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


def _load_archive(archive: Path) -> Record:
    snapshot = read_object(archive.read_bytes())
    changed = False
    for row in obj(snapshot.get("records")).values():
        for tool in array(obj(row).get("toolTelemetry")):
            for fields in _tool_files(obj(tool)):
                if (path := string(fields[0])) and (safe := redact_path(path)) != path:
                    fields[0] = safe
                    changed = True
    if changed:
        _publish(archive, snapshot)
    return snapshot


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
    existing = _load_archive(archive) if archive.is_file() else {}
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
    prior_live = strings(existing.get("liveKeys"))
    known_order = prior_live if "liveKeys" in existing else None
    archived, live_keys = _reconcile(prior_records, known_order, observed)
    # A writer can pause at a line boundary while rewriting the transcript.
    if live_keys == prior_live[: len(live_keys)]:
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
    rows = []
    system = next((p for p in path.parents if p.name == ".system_generated"), None)
    with path.open("rb") as stream:
        for record in transcript_records(stream, stamp[2]):
            row = _safe_record(record)
            if "at" not in row:
                continue
            step = count(row.get("step"))
            sidecar = (
                system / "steps" / str(step) / "output.txt"
                if system and step is not None
                else None
            )
            rows.append(row | step_telemetry(record, sidecar, expected))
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
        directory / "archives" / "antigravity" / digest([store.source_id, str(root)])
    )
    archives.mkdir(parents=True, exist_ok=True)
    for parent in (directory, directory / "archives", archives.parent):
        _sync(parent)
    current: Record = {}
    deferred: set[str] = set()
    recognized = tuple(
        sorted(
            set(store.instructions.get(_HARNESS, ()))
            | set(store.on_demand_instructions.get(_HARNESS, ()))
        )
    )
    snapshot_identity = {
        "snapshotVersion": _SNAPSHOT_VERSION,
        "expectedHash": digest(recognized),
    }
    transcripts = _transcripts(root) if root.exists() else {}
    for path, parts in sorted(transcripts.items()):
        key = digest(path.relative_to(root).as_posix())
        archive = archives / f"{key}.json"
        parts = sorted(parts)
        stamp = [signature(part) for part in parts]
        saved = previous.get(key)
        cursor = obj(saved)
        committed = cursor.get("stamp", saved)
        unchanged = all(
            cursor.get(name) == value for name, value in snapshot_identity.items()
        )
        if not replay and unchanged and committed == stamp and "archiveStamp" in cursor:
            current[key] = cursor
            continue
        thread = f"{store.source_id}:{_transcript_id(root, path)}"
        try:
            snapshot = _snapshot(
                parts,
                archive,
                thread,
                stamp,
                committed if unchanged and not replay else None,
                recognized,
            )
        except _IncompleteTranscript:
            deferred.add(key)
            if key in previous:
                current[key] = saved
            continue
        if snapshot is not None:
            _emit(store, key, snapshot)
        current[key] = snapshot_identity | {
            "stamp": stamp,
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
        snapshot = _load_archive(archive)
        _emit(store, key, snapshot)
        if key in deferred:
            continue
        cursor = {
            "stamp": snapshot.get("stamp"),
            "archiveStamp": _archive_stamp(archive),
        }
        if "liveKeys" in snapshot:
            cursor["snapshotVersion"] = _SNAPSHOT_VERSION
        current[key] = cursor
    if not current and not root.exists():
        raise FileNotFoundError(root)
    return current


def _emit(store: Store, key: str, snapshot: Record) -> None:
    thread = string(snapshot.get("thread"))
    if thread is None:
        raise ValueError(f"Invalid Antigravity snapshot: {key}")
    first_at = None
    workspace: tuple[int, str] | None = None
    for record_id, value in obj(snapshot.get("records")).items():
        row = obj(value)
        at = count(row.get("at"))
        if at is None or not store.includes(at):
            continue
        first_at = at if first_at is None else min(first_at, at)
        if (key_hash := string(row.get("repoKey"))) and re.fullmatch(
            r"[a-f0-9]{64}", key_hash
        ):
            candidate = (at, key_hash)
            workspace = candidate if workspace is None else min(workspace, candidate)
        native_id = string(row.get("legacyId")) or record_id
        span_id = digest([store.source_id, key, native_id])
        kind = _ORIGINS.get(string(row.get("origin")) or "", "system")
        base = Span(
            span_id, thread, _HARNESS, kind, at, f"antigravity:{key}:{native_id}"
        )
        _emit_step(store, row, base)
    if first_at is not None:
        native_id = thread.removeprefix(f"{store.source_id}:")
        store.thread(
            thread,
            _HARNESS,
            first_at,
            first_at,
            native_session_id=native_id,
            repo_key=workspace[1] if workspace else None,
        )


def _emit_step(store: Store, row: Record, base: Span) -> None:
    thread, at, span_id = base.thread_id, base.started_ms, base.id
    code = result_exit_code(None, row.get("exitCode"))
    error = string(row.get("errorHash"))
    status = string(row.get("status"))
    if error is None and (row.get("error") or status == "ERROR"):
        error = normalize_error_hash(None, code)
    if "system" in row:
        delivered = strings(row.get("delivered"))
        store.provenance(
            thread, _HARNESS, system=string(row.get("system")), delivered=delivered
        )

    tokens = obj(row.get("tokens")).copy()
    context_total = None
    if base.kind == "llm" and row.get("type") == "PLANNER_RESPONSE":
        fresh, cached = (
            count(tokens.get("inputTokens")),
            count(tokens.get("cacheReadTokens")),
        )
        if fresh is not None or cached is not None:
            context_total = (fresh or 0) + (cached or 0)
        tokens["inputIncludesCache"] = False
    result = _result_fields(obj(row.get("result")))
    model = string(row.get("model"))
    completion = replace(
        base,
        executed_model=model,
        tokens=tokens,
        context_total_tokens=context_total,
        error_hash=error,
        exit_code=code,
        **result,
    )
    store.span(completion)
    replaced = store.db.execute(
        """DELETE FROM spans WHERE thread_id=? AND started_at_ms=?
           AND parent_span_id=? AND kind='tool' AND source_id=? RETURNING span_id""",
        (thread, at, span_id, store.source_id),
    ).fetchall()
    store.db.executemany("DELETE FROM span_file_ops WHERE span_id=?", replaced)
    failed = bool(row.get("error")) or status in _FAILED or code not in (0, None)
    tools = array(row.get("toolTelemetry"))
    for index, name in enumerate(array(row.get("tools"))):
        tool_id = digest([span_id, index])
        tool = obj(tools[index]) if index < len(tools) else {}
        tool_name = string(name)
        kind = string(tool.get("verifyKind"))
        tool_span = replace(
            base,
            id=tool_id,
            kind="tool",
            parent_id=span_id,
            locator=f"{base.locator}:{index}",
            tool_name=tool_name,
            verify_kind=kind
            if kind in {"test", "build", "typecheck", "lint"}
            else classify_verify_kind(tool_name),
        )
        store.span(tool_span)
        if index < len(tools):
            _emit_tool(store, tool_span, tool, failed)


def _result_fields(row: Record) -> ResultFields:
    chars = count(row.get("result_chars"))
    tokens = count(row.get("result_tokens_est"))
    hashed = string(row.get("result_hash"))
    representation = string(row.get("result_repr"))
    if chars is None or tokens is None or not hashed or not representation:
        return {}
    return {
        "result_chars": chars,
        "result_tokens_est": tokens,
        "result_hash": hashed,
        "result_repr": representation,
    }


def _tool_files(tool: Record) -> Iterator[list[object]]:
    for value in array(tool.get("files")):
        fields = array(value)
        if len(fields) == 3:
            yield fields


def _emit_tool(store: Store, span: Span, tool: Record, failed: bool) -> None:
    thread, at = span.thread_id, span.started_ms
    if tool.get("worktree") is True:
        store.thread(thread, _HARNESS, at, at, worktree_trigger="git_worktree_add")
    for raw_path, raw_op, raw_stats in _tool_files(tool):
        path, op = string(raw_path), string(raw_op)
        if not path or not op:
            continue
        stats = array(raw_stats)
        counts = (
            (count(stats[0]), count(stats[1]), string(stats[2]))
            if len(stats) == 3
            else None
        )
        store.file_op(span.id, thread, path, op, stats=counts)
        parts = PurePosixPath(path).parts
        if op == "read" and not failed and len(parts) >= 2 and parts[-1] == "SKILL.md":
            store.provenance(thread, _HARNESS, loaded=[parts[-2]])
