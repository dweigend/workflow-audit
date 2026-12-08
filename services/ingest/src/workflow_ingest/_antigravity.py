import os
import tempfile
from pathlib import Path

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

_TOKENS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cacheReadTokens": "cache_read_tokens",
}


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


def _snapshot(
    path: Path,
    archive: Path,
    thread: str,
    stamp: list[int],
    committed: object,
) -> Record:
    existing = read_object(archive.read_bytes()) if archive.exists() else {}
    if existing.get("stamp") == stamp:
        return existing
    prior_records = obj(existing.get("records"))
    archived = prior_records.copy()
    occurrences: dict[str, int] = {}
    with path.open("rb") as stream:
        for raw in lines(stream, remaining=stamp[2]):
            row = _safe_record(read_object(raw))
            if "at" not in row:
                continue
            # A step index can be reused. Include its observed metadata and occurrence.
            anchor = digest(
                [
                    row.get(key)
                    for key in (
                        "step",
                        "at",
                        "origin",
                        "type",
                        "model",
                        "tools",
                        "tokens",
                    )
                ]
            )
            occurrence = occurrences.get(anchor, 0) + 1
            occurrences[anchor] = occurrence
            archived[f"{anchor}:{occurrence}"] = row
    if signature(path) != stamp:
        raise OSError(f"Antigravity transcript changed during snapshot: {path}")
    snapshot = {"stamp": stamp, "thread": thread, "records": archived}
    _publish(archive, snapshot)
    if existing and existing.get("stamp") == committed:
        snapshot["records"] = {
            key: row for key, row in archived.items() if prior_records.get(key) != row
        }
    return snapshot


def collect(store: Store, root: Path, directory: Path, previous: Record) -> Record:
    archives = (
        directory / "archives" / "antigravity" / digest([store.source_id, str(root)])
    )
    archives.mkdir(parents=True, exist_ok=True)
    for parent in (directory, directory / "archives", archives.parent):
        _sync(parent)
    current: Record = {}
    if root.exists():
        for path in walk(root):
            if path.name != "transcript_full.jsonl":
                continue
            key = digest(path.relative_to(root).as_posix())
            archive = archives / f"{key}.json"
            stamp = signature(path)
            current[key] = stamp
            if previous.get(key) != stamp or not archive.is_file():
                thread = f"{store.source_id}:{_transcript_id(root, path)}"
                _emit(
                    store,
                    key,
                    _snapshot(path, archive, thread, stamp, previous.get(key)),
                )
    for archive in sorted(archives.glob("*.json")):
        if archive.stem in current:
            continue
        snapshot = read_object(archive.read_bytes())
        stamp = snapshot.get("stamp")
        current[archive.stem] = stamp
        if previous.get(archive.stem) != stamp:
            _emit(store, archive.stem, snapshot)
    if not current and not root.exists():
        raise FileNotFoundError(root)
    return current


def _emit(store: Store, key: str, snapshot: Record) -> None:
    thread = string(snapshot.get("thread"))
    if thread is None:
        raise ValueError(f"Invalid Antigravity snapshot: {key}")
    for native_id, value in obj(snapshot.get("records")).items():
        row = obj(value)
        at = count(row.get("at"))
        if at is None or not store.includes(at):
            continue
        origin = row.get("origin")
        kind = {"MODEL": "llm", "USER_EXPLICIT": "user"}.get(
            string(origin) or "", "system"
        )
        span_id = digest([store.source_id, key, native_id])
        locator = f"antigravity:{key}:{native_id}"
        error = (
            digest([row.get("status"), row.get("errorCode"), row.get("exitCode")])
            if row.get("error") or row.get("status") in ("ERROR", "INVALID")
            else None
        )
        store.span(
            Span(
                span_id,
                thread,
                "antigravity",
                kind,
                at,
                locator,
                executed_model=string(row.get("model")),
                tokens=obj(row.get("tokens")),
                error_hash=error,
            )
        )
        for index, tool_name in enumerate(array(row.get("tools"))):
            store.span(
                Span(
                    digest([span_id, index]),
                    thread,
                    "antigravity",
                    "tool",
                    at,
                    f"{locator}:{index}",
                    parent_id=span_id,
                    tool_name=string(tool_name),
                )
            )
