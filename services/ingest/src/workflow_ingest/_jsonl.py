from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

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
    files: dict[str, LogFile] = {}
    for location in ("archived_sessions", "sessions"):
        directory = root / location
        if directory.is_dir():
            for path in walk(directory):
                if path.name.endswith((".jsonl", ".zst")):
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
        if file.path.suffix == ".zst":
            state: Record = {}
            with decompress(file.path) as stream:
                for index, raw in enumerate(lines(stream), 1):
                    collector(store, parse(raw), state, file.key, index)
            current[file.key] = {"stamp": stamp}
            continue

        with file.path.open("rb") as stream:
            offset, index = resume(stream, saved, stamp[2])
            state = obj(saved.get("state")).copy() if offset else {}
            stream.seek(offset)
            for raw in lines(stream, remaining=stamp[2] - offset):
                index += 1
                offset += len(raw)
                collector(store, parse(raw), state, file.key, index)
            current[file.key] = position(stream, offset, index, stamp) | {
                "state": state
            }
    return current


def record_id(store: Store, key: str, index: int, suffix: str) -> str:
    return digest([store.source_id, key, index, suffix])
