from collections.abc import Callable, Iterable
from pathlib import Path

from ._files import _anchor, decompress, lines, signature, walk
from ._store import Store
from ._values import Record, count, digest, obj, read_object

Collector = Callable[[Store, Record, Record, str, int], None]


type LogFile = tuple[str, Path]


def claude_files(root: Path) -> Iterable[LogFile]:
    return (
        (path.relative_to(root).as_posix(), path)
        for path in walk(root)
        if path.suffix == ".jsonl" and not path.name.startswith("api-request")
    )


def codex_files(root: Path) -> Iterable[LogFile]:
    if not root.is_dir():
        raise NotADirectoryError(root)
    files = {}
    for location in ("archived_sessions", "sessions"):
        directory = root / location
        if not directory.is_dir():
            continue
        for path in walk(directory):
            if not path.name.endswith((".jsonl", ".zst")):
                continue
            key = path.name.removesuffix(".zst")
            if not key.endswith(".jsonl"):
                key += ".jsonl"
            files[key] = path
    return sorted(files.items())


def collect_logs(
    store: Store,
    previous: Record,
    files: Iterable[LogFile],
    collector: Collector,
) -> Record:
    current = previous.copy()
    for key, path in files:
        try:
            stamp = signature(path)
            saved = obj(previous.get(key))
            if stamp == saved.get("stamp"):
                continue
            compressed = path.suffix == ".zst"
            source = decompress(path) if compressed else path.open("rb")
        except FileNotFoundError:
            continue
        with source as stream:
            offset = 0 if compressed else count(saved.get("offset")) or 0
            if offset and (
                offset > stamp[2] or _anchor(stream, offset) != saved.get("anchor")
            ):
                offset = 0
            index = (count(saved.get("line")) or 0) if offset else 0
            state = obj(saved.get("state")).copy() if offset else {}
            if not compressed:
                stream.seek(offset)
            remaining = None if compressed else stamp[2] - offset
            for raw in lines(stream, remaining=remaining):
                index += 1
                offset += len(raw)
                collector(store, read_object(raw), state, key, index)
            cursor: Record = {"stamp": stamp}
            if not compressed:
                cursor.update(
                    offset=offset,
                    line=index,
                    anchor=_anchor(stream, offset),
                    state=state,
                )
            current[key] = cursor
    return current


def record_id(store: Store, key: str, index: int, suffix: str) -> str:
    return digest([store.source_id, key, index, suffix])
