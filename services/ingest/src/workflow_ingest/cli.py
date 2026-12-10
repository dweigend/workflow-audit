import argparse
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from . import _antigravity, _claude, _codex, _git, _t3
from ._config import Source, load_config
from ._jsonl import claude_files, codex_files, collect_logs
from ._store import Store, connect, recompute_review_chains
from ._values import Record, iso_ms, obj


def _collect(
    store: Store,
    source: Source,
    data: Path,
    previous: Record,
    *,
    replay: bool,
) -> Record:
    adapter = source.adapter
    path = source.path
    if path is None:
        raise ValueError(f"{store.source_id}: path is required")
    if adapter == "antigravity_jsonl":
        return _antigravity.collect(store, path, data, previous, replay=replay)
    if replay:
        previous = {}
    if adapter == "t3_sqlite":
        return _t3.collect(store, path, previous)
    if adapter == "git_repos":
        return _git.collect(store, path, source.mainline, previous)
    files, collect = (
        (claude_files, _claude.collect)
        if adapter == "claude_jsonl"
        else (codex_files, _codex.collect)
    )
    return collect_logs(store, previous, files(path), collect)


def _run_source(
    store: Store, source: Source, data: Path, replay: bool, t3_sources: set[str]
) -> None:
    store.db.execute("BEGIN IMMEDIATE")
    with store.db:
        previous = store.cursor()
        identity = [source.adapter, str(source.path) if source.path else None]
        cursor = (
            obj(previous.get("cursor")) if identity == previous.get("source") else {}
        )
        current = _collect(store, source, data, cursor, replay=replay)
        store.refresh_threads(t3_sources)
        if source.adapter in {"t3_sqlite", "git_repos"}:
            recompute_review_chains(store.db)
        store.checkpoint(
            source.adapter, previous, {"source": identity, "cursor": current}
        )


def _data_path(directory: Path, sources: dict[str, Source]) -> Path:
    if any(
        (ancestor / ".git").exists() for ancestor in (directory, *directory.parents)
    ):
        raise ValueError("The data directory must be outside Git worktrees")
    path = directory / "ingest.sqlite"
    core_files = {
        path.with_name(path.name + suffix)
        for suffix in ("", "-wal", "-shm", "-journal")
    }
    if any(source.path in core_files for source in sources.values()):
        raise ValueError(
            "An input source cannot use a path reserved for the ingest database"
        )
    for filename in core_files:
        if filename.is_symlink() or (
            filename.exists() and filename.stat().st_nlink > 1
        ):
            raise ValueError(
                f"Store files must be owned by the ingest directory: {filename}"
            )
    directory.mkdir(parents=True, exist_ok=True)
    return path


def run(options: argparse.Namespace) -> None:
    since = options.since
    config = load_config(options.overlay, options.data_dir)
    sources = {
        name: source for name, source in config.sources.items() if source.enabled
    }
    selected = options.source or list(sources)
    unknown = set(selected) - sources.keys()
    if unknown:
        raise ValueError(f"Unknown or disabled sources: {', '.join(sorted(unknown))}")
    data = config.data_dir
    assert data is not None
    t3_sources = {"t3", "t3_sqlite"} | {
        name for name, source in config.sources.items() if source.adapter == "t3_sqlite"
    }
    # T3 review classification uses native writes.
    order = {"t3_sqlite": 1, "git_repos": 2}
    selected = sorted(
        dict.fromkeys(selected), key=lambda name: order.get(sources[name].adapter, 0)
    )
    path = _data_path(data, config.sources)
    with closing(connect(path)) as connection:
        replay = options.backfill or since is not None
        for name in selected:
            _run_source(
                Store(connection, name, since), sources[name], data, replay, t3_sources
            )


def _since(value: str) -> int:
    result = iso_ms(value)
    if result is None:
        raise argparse.ArgumentTypeError(
            "expected an ISO date or timestamp at or after 1970-01-01"
        )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(prog="workflow-ingest")
    command = parser.add_subparsers(dest="command", required=True).add_parser("run")
    command.add_argument("--since", type=_since, metavar="ISO")
    command.add_argument("--backfill", action="store_true")
    command.add_argument("--source", action="append", metavar="NAME")
    command.add_argument("--overlay", type=Path, metavar="DIR")
    command.add_argument("--data-dir", type=Path, metavar="DIR")
    try:
        run(parser.parse_args())
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        subprocess.SubprocessError,
    ) as error:
        print(f"workflow-ingest: {error}", file=sys.stderr)
        return 1
    return 0
