import argparse
import sqlite3
import subprocess
import sys
from contextlib import ExitStack, closing
from pathlib import Path

from jsonschema.exceptions import ValidationError as SchemaError

from . import _antigravity, _artifacts, _claude, _codex, _git, _guard, _sidecar, _t3
from ._config import Source, load_config
from ._jsonl import LogFile, claude_files, codex_files, collect_logs
from ._store import Store, connect
from ._values import Record, iso_ms, obj


def _collect(
    store: Store,
    source: Source,
    overlay: Path,
    data: Path,
    previous: Record,
    *,
    replay: bool,
) -> Record:
    adapter = source.adapter
    path = source.path
    if adapter == "artifact_manifest":
        return _artifacts.collect(store, source.artifacts, overlay)
    if path is None:
        raise ValueError(f"{store.source_id}: path is required")
    if adapter == "antigravity_jsonl":
        return _antigravity.collect(store, path, data, previous, replay=replay)
    if replay:
        previous = {}
    if adapter == "t3_sqlite":
        return _t3.collect(store, path, previous)
    if adapter == "claude_jsonl":
        return collect_logs(store, previous, claude_files(path), _claude.collect)
    if adapter == "codex_jsonl":
        return collect_logs(store, previous, codex_files(path), _codex.collect)
    if adapter == "git_repos":
        return _git.collect(store, path, source.mainline, previous)
    return collect_logs(
        store, previous, [LogFile(path.name, path)], _guard.collect, _guard.parse
    )


def _run_source(
    store: Store, source: Source, overlay: Path, data: Path, replay: bool
) -> None:
    store.db.execute("BEGIN IMMEDIATE")
    with store.db:
        previous = store.cursor()
        identity = [source.adapter, str(source.path) if source.path else None]
        cursor = (
            obj(previous.get("cursor")) if identity == previous.get("source") else {}
        )
        current = _collect(store, source, overlay, data, cursor, replay=replay)
        store.refresh_on_demand_instructions()
        store.refresh_threads()
        store.checkpoint(
            source.adapter, previous, {"source": identity, "cursor": current}
        )


def _data_path(directory: Path, sources: dict[str, Source]) -> Path:
    if any(
        (ancestor / ".git").exists() for ancestor in (directory, *directory.parents)
    ):
        raise ValueError("The data directory must be outside Git worktrees")
    path = directory / "ingest.sqlite"
    core_files = _sidecar.sqlite_files(path)
    reserved = (*core_files, *_sidecar.sqlite_files(directory / _sidecar.FILENAME))
    for source in sources.values():
        inputs = {
            source.path,
            *(artifact.path for artifact in source.artifacts.values()),
        }
        if inputs.intersection(reserved):
            raise ValueError(
                "An input source cannot use an ingest store or SQLite sidecar path"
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
    overlay, config = load_config(options.overlay, options.data_dir)
    sources = {
        name: source for name, source in config.sources.items() if source.enabled
    }
    selected = options.source or list(sources)
    unknown = set(selected) - sources.keys()
    if unknown:
        raise ValueError(f"Unknown or disabled sources: {', '.join(sorted(unknown))}")
    data = config.data_dir
    assert data is not None
    instructions = {
        name: tuple(spec.instruction_paths) for name, spec in config.startup.items()
    }
    on_demand = {
        name: tuple(paths) for name, paths in config.on_demand_instruction_paths.items()
    }
    for mapping in (instructions, on_demand):
        if "claude" in mapping:
            mapping.setdefault("claude_code", mapping["claude"])

    # T3 review classification uses native writes, and Git lanes use T3 metadata.
    order = {"t3_sqlite": 1, "git_repos": 2}
    selected = sorted(
        dict.fromkeys(selected), key=lambda name: order.get(sources[name].adapter, 0)
    )
    path = _data_path(data, config.sources)
    with ExitStack() as stack:
        connection = stack.enter_context(closing(connect(path)))
        sidecar = (
            stack.enter_context(_sidecar.open_store(data))
            if options.transcript_sidecar or config.sidecar.enabled
            else None
        )
        for name in selected:
            store = Store(connection, name, since, instructions, on_demand)
            _run_source(
                store,
                sources[name],
                overlay,
                data,
                options.backfill or since is not None,
            )
            if sidecar is not None:
                _sidecar.collect(
                    sidecar, name, sources[name], since=since, replay=options.backfill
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
    command.add_argument(
        "--transcript-sidecar",
        action="store_true",
        help="Index local transcript excerpts and diffs in a private SQLite file",
    )
    command.add_argument("--source", action="append", metavar="NAME")
    command.add_argument("--overlay", type=Path, metavar="DIR")
    command.add_argument("--data-dir", type=Path, metavar="DIR")
    try:
        run(parser.parse_args())
    except (
        OSError,
        sqlite3.Error,
        ValueError,
        SchemaError,
        subprocess.SubprocessError,
    ) as error:
        print(f"workflow-ingest: {error}", file=sys.stderr)
        return 1
    return 0
