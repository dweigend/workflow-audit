import os
import re
import tempfile
from bisect import bisect_left
from collections import defaultdict, deque
from collections.abc import Iterator
from difflib import SequenceMatcher
from pathlib import Path

from . import _values as v
from ._antigravity_steps import snapshot_record
from ._extract import normalize_error_hash, result_exit_code
from ._files import lines, redact_path, signature, walk
from ._recording import file_stats
from ._store import Span, Store
from ._values import Record

_SNAPSHOT_VERSION = 5

_HARNESS = "antigravity"
_ORIGINS = {"MODEL": "llm", "USER_EXPLICIT": "user"}


class _IncompleteTranscript(Exception):
    pass


def _transcript_id(root: Path, path: Path) -> str:
    relative = path.relative_to(root)
    parts = relative.parts
    if ".system_generated" in parts and (index := parts.index(".system_generated")):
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
    return v.encode({key: row[key] for key in row.keys() - {"legacyId"}})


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
    old = [_contents(row) for row in previous]
    new = [v.encode(row) for row in observed]
    exact = SequenceMatcher(None, old, new, autojunk=False)
    assigned: dict[int, str] = {}
    old_start = new_start = 0
    for old_end, new_end, size in exact.get_matching_blocks():
        for index in range(new_start, new_end):
            candidates = positions[_anchor(observed[index])]
            offset = bisect_left(candidates, old_start)
            if offset < len(candidates) and candidates[offset] < old_end:
                old_start = candidates[offset] + 1
                assigned[index] = keys[old_start - 1]
        assigned.update(
            zip(range(new_end, new_end + size), keys[old_end : old_end + size])
        )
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
            while True:
                occurrences[anchor] += 1
                key = f"{anchor}:{occurrences[anchor]}"
                if key not in archived:
                    break
        if legacy_id := v.obj(prior.get(key)).get("legacyId"):
            row = row | {"legacyId": legacy_id}
        archived[key] = row
        live_keys.append(key)
    return archived, live_keys


def _snapshot(
    store: Store,
    key: str,
    paths: list[Path],
    stamp: list[list[int]],
    thread: str,
    existing: Record,
) -> Record:
    capture = store.text_sink is not None
    steps = [
        step
        for path, part in zip(paths, stamp, strict=True)
        for step in _read_snapshot(path, part, capture)
    ]
    prior_records = v.obj(existing.get("records"))
    prior_live = v.strings(existing.get("liveKeys"))
    known_order = prior_live if "liveKeys" in existing else None
    archived, live_keys = _reconcile(
        prior_records, known_order, [row for row, _ in steps]
    )
    if capture:
        for record_id, (row, body) in zip(live_keys, steps, strict=True):
            at = v.count(row.get("at"))
            if at is None or not store.includes(at):
                continue
            native_id = (
                v.string(v.obj(archived[record_id]).get("legacyId")) or record_id
            )
            span_id = v.digest([store.source_id, key, native_id])
            origin = row.get("origin")
            if origin == "USER_EXPLICIT":
                store.text(thread, span_id, at, "user", "text", body)
            elif row.get("type") == "GENERIC":
                store.text(thread, span_id, at, "tool", "result", body)
            elif origin == "MODEL":
                store.text(thread, span_id, at, "assistant", "text", body)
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


def _read_snapshot(
    path: Path, stamp: list[int], capture: bool
) -> list[tuple[Record, str | None]]:
    rows = []
    system = next((p for p in path.parents if p.name == ".system_generated"), None)
    with path.open("rb") as stream:
        for raw in lines(stream, remaining=stamp[2], include_tail=True):
            row, body = snapshot_record(v.read_object(raw), system)
            if row:
                rows.append((row, body[:20_000] if capture and body else None))
    if signature(path) != stamp:
        raise _IncompleteTranscript
    return rows


def _transcripts(root: Path) -> dict[Path, list[Path]]:
    layouts: dict[str, dict[Path, list[Path]]] = {
        "transcript": defaultdict(list),
        "legacy": {},
        "transcript_full": defaultdict(list),
    }
    for path in walk(root):
        if path.name == "transcript_full.jsonl":
            layouts["legacy"][path] = [path]
        elif path.suffix == ".jsonl" and path.parent.name in {
            "transcript",
            "transcript_full",
        }:
            chunks = path.parent.parent
            if (chunks.name, chunks.parent.name) == ("chunks", "logs"):
                layouts[path.parent.name][
                    chunks.parent / "transcript_full.jsonl"
                ].append(path)
    # Preserve one archive identity and ranking across export layouts.
    return layouts["transcript"] | layouts["legacy"] | layouts["transcript_full"]


def _archive_stamp(path: Path) -> list[int]:
    _, _, size, modified, _ = signature(path)
    return [modified, size]


def collect(
    store: Store, root: Path, directory: Path, previous: Record, *, replay: bool
) -> Record:
    archives = (
        directory / "archives" / "antigravity" / v.digest([store.source_id, str(root)])
    )
    archives.mkdir(parents=True, exist_ok=True)
    for parent in (directory, directory / "archives", archives.parent):
        _sync(parent)
    transcripts = _transcripts(root) if root.exists() else {}
    live = {v.digest(path.relative_to(root).as_posix()): path for path in transcripts}
    current: Record = {}
    archived_keys = {archive.stem for archive in archives.glob("*.json")}
    if not root.exists() and not archived_keys:
        raise FileNotFoundError(root)
    for key in sorted(archived_keys | live.keys()):
        archive = archives / f"{key}.json"
        saved = v.obj(previous.get(key))
        path = live.get(key)
        parts = sorted(transcripts[path]) if path is not None else []
        stamp = [signature(part) for part in parts] if path is not None else None
        archived = key in archived_keys
        unchanged = archived and saved.get("archiveStamp") == _archive_stamp(archive)
        live_unchanged = (
            saved.get("stamp") == stamp
            and saved.get("snapshotVersion") == _SNAPSHOT_VERSION
        )
        if not replay and unchanged and (stamp is None or live_unchanged):
            current[key] = saved
            continue
        existing = _load_archive(archive) if archived else {}
        snapshot = existing
        stale = (
            stamp != existing.get("stamp")
            or existing.get("version") != _SNAPSHOT_VERSION
        )
        # A published archive can outlive a failed sidecar commit.
        reread = stale or (store.text_sink is not None and not live_unchanged)
        if path is not None and stamp is not None and (replay or reread):
            thread = f"{store.source_id}:{_transcript_id(root, path)}"
            try:
                snapshot = _snapshot(store, key, parts, stamp, thread, existing)
            except _IncompleteTranscript:
                # Keep the committed cursor while a writer is replacing the live log.
                if existing and (replay or not unchanged):
                    _emit(store, key, existing)
                if key in previous:
                    current[key] = saved
                continue
            _publish(archive, snapshot)
        prior = (
            v.obj(existing.get("records"))
            if not replay and unchanged and snapshot is not existing
            else {}
        )
        _emit(store, key, snapshot, prior=prior)
        current[key] = {
            "stamp": snapshot.get("stamp"),
            "snapshotVersion": snapshot.get("version"),
            "archiveStamp": _archive_stamp(archive),
        }
    return current


def _emit(
    store: Store, key: str, snapshot: Record, *, prior: Record | None = None
) -> None:
    thread = v.string(snapshot.get("thread"))
    if thread is None:
        raise ValueError(f"Invalid Antigravity snapshot: {key}")
    first_at = None
    repository = None
    for record_id, value in v.obj(snapshot.get("records")).items():
        if prior is not None and record_id in prior and prior[record_id] == value:
            continue
        row = v.obj(value)
        at = v.count(row.get("at"))
        if at is None or not store.includes(at):
            continue
        first_at = at if first_at is None else min(first_at, at)
        if (key_hash := v.string(row.get("repoKey"))) and re.fullmatch(
            r"[a-f0-9]{64}", key_hash
        ):
            candidate = (at, key_hash)
            repository = candidate if repository is None else min(repository, candidate)
        native_id = v.string(row.get("legacyId")) or record_id
        span_id = v.digest([store.source_id, key, native_id])
        kind = _ORIGINS.get(v.string(row.get("origin")) or "", "system")
        base = Span(span_id, thread, _HARNESS, kind, at)
        _emit_step(store, row, base)
    if first_at is not None:
        native = thread.removeprefix(f"{store.source_id}:")
        store.thread(
            thread,
            _HARNESS,
            first_at,
            first_at,
            native_session_id=native,
            repo_key=repository[1] if repository else None,
        )


def _emit_step(store: Store, row: Record, base: Span) -> None:
    thread, at, span_id = base.thread_id, base.started_at_ms, base.span_id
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
    result = v.obj(row.get("result"))
    base.executed_model = v.string(row.get("model"))
    base.tokens = tokens
    base.context_total_tokens = context_total
    base.error_hash = error
    base.exit_code = code
    chars, estimated = (
        v.count(result.get(k)) for k in ("result_chars", "result_tokens_est")
    )
    if (
        chars is not None
        and estimated is not None
        and (hashed := v.string(result.get("result_hash")))
    ):
        base.result_chars, base.result_tokens_est, base.result_hash = (
            chars,
            estimated,
            hashed,
        )
    store.span(base)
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
        tool_span = Span(
            tool_id,
            thread,
            _HARNESS,
            "tool",
            at,
            parent_span_id=span_id,
            is_verify=verify,
            exit_code=code if verify and len(names) == 1 else None,
            tool_name=v.string(name),
        )
        store.span(tool_span)
        _emit_tool(store, tool_span, tool)


def _tool_files(tool: Record) -> Iterator[list[object]]:
    for value in v.array(tool.get("files")):
        fields = v.array(value)
        if len(fields) == 3:
            yield fields


def _emit_tool(store: Store, span: Span, tool: Record) -> None:
    thread, at = span.thread_id, span.started_at_ms
    if tool.get("worktree") is True:
        store.thread(thread, _HARNESS, at, at, worktree_trigger="git_worktree_add")
    for raw_path, raw_op, raw_stats in _tool_files(tool):
        path, op = v.string(raw_path), v.string(raw_op)
        if path and op:
            store.file_op(
                span.span_id, thread, path, op, stats=file_stats(v.array(raw_stats))
            )
