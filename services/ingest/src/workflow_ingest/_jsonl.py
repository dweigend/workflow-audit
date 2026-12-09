from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from ._files import decompress, lines, position, resume, signature, walk
from ._store import Store
from ._values import Record, digest, obj, read_object

Collector = Callable[[Store, Record, Record, str, int], None]


@dataclass(frozen=True)
class LogFile:
    key: str
    path: Path


def claude_files(root: Path) -> Iterable[LogFile]:
    return (
        LogFile(path.relative_to(root).as_posix(), path)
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
            files[key] = LogFile(key, path)
    return (files[key] for key in sorted(files))


def collect_logs(
    store: Store,
    previous: Record,
    files: Iterable[LogFile],
    collector: Collector,
    parse: Callable[[bytes], Record] = read_object,
) -> Record:
    current = previous.copy()
    for file in files:
        stamp = signature(file.path)
        saved = obj(previous.get(file.key))
        if stamp == saved.get("stamp"):
            continue
        compressed = file.path.suffix == ".zst"
        source = decompress(file.path) if compressed else file.path.open("rb")
        with source as stream:
            offset, index = (0, 0) if compressed else resume(stream, saved, stamp[2])
            state = obj(saved.get("state")).copy() if offset else {}
            if not compressed:
                stream.seek(offset)
            remaining = None if compressed else stamp[2] - offset
            for raw in lines(stream, remaining=remaining):
                index += 1
                offset += len(raw)
                collector(store, parse(raw), state, file.key, index)
            if compressed:
                current[file.key] = {"stamp": stamp}
            else:
                cursor = position(stream, offset, index, stamp)
                cursor["state"] = state
                current[file.key] = cursor
    return current


def transcript_records(stream: IO[bytes], size: int) -> Iterable[Record]:
    for raw in lines(stream, remaining=size, include_tail=True):
        if raw.strip():
            try:
                yield read_object(raw, strict=True)
            except ValueError:
                # The next stamp can include the rest of an incomplete record.
                continue


def record_id(store: Store, key: str, index: int, suffix: str) -> str:
    return digest([store.source_id, key, index, suffix])
