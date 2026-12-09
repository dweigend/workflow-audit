import hashlib
import os
import subprocess
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

from ._extract import normalize_rel_path
from ._values import Record, count, string

_ANCHOR_BYTES = 4096


def walk(root: Path) -> Iterator[Path]:
    if not root.is_dir():
        raise NotADirectoryError(root)

    def fail(error: OSError) -> None:
        raise error

    for directory, folders, names in os.walk(root, onerror=fail):
        folders.sort()
        yield from (Path(directory) / name for name in sorted(names))


def signature(path: Path) -> list[int]:
    stat = path.stat()
    return [stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns]


def _anchor(stream: IO[bytes], offset: int) -> str:
    stream.seek(0)
    head = stream.read(min(_ANCHOR_BYTES, offset))
    stream.seek(max(0, offset - _ANCHOR_BYTES))
    tail = stream.read(min(_ANCHOR_BYTES, offset))
    return hashlib.sha256(head + tail).hexdigest()


def resume(stream: IO[bytes], previous: Record, size: int) -> tuple[int, int]:
    offset = count(previous.get("offset")) or 0
    line = count(previous.get("line")) or 0
    if (
        offset
        and offset <= size
        and _anchor(stream, offset) == string(previous.get("anchor"))
    ):
        return offset, line
    return 0, 0


def position(stream: IO[bytes], offset: int, line: int, stamp: list[int]) -> Record:
    return {
        "stamp": stamp,
        "offset": offset,
        "line": line,
        "anchor": _anchor(stream, offset),
    }


def lines(
    stream: IO[bytes], *, remaining: int | None = None, include_tail: bool = False
) -> Iterator[bytes]:
    while remaining is None or remaining > 0:
        item = stream.readline(-1 if remaining is None else remaining)
        if not item or (
            remaining is not None and not include_tail and not item.endswith(b"\n")
        ):
            break
        if remaining is not None:
            remaining -= len(item)
        yield item


@contextmanager
def decompress(path: Path) -> Generator[IO[bytes]]:
    with subprocess.Popen(
        ["zstd", "-dc", "--", str(path)], stdout=subprocess.PIPE
    ) as process:
        assert process.stdout is not None
        try:
            yield process.stdout
        except BaseException:
            process.kill()
            raise
        if process.wait():
            raise OSError(f"Could not decompress {path}")


def redact_path(path: str) -> str:
    if path.startswith("/"):
        return normalize_rel_path(path)
    if path.lower().startswith(("home/", "users/")):
        return normalize_rel_path("/" + path)
    return path


def private_rel_path(path: str, root: str | None = None) -> str:
    return redact_path(normalize_rel_path(path, root))
