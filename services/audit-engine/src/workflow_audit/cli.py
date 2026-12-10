import argparse
import json
import re
import sqlite3
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import db, flythrough
from .config import Settings, load_settings
from .startup import measure_startup
from .tabs import compare, context, files, graph, reviews, worktrees

_TABS = ("filters", "reviews", "context", "worktrees") + (
    "files",
    "compare",
    "graph",
    "all",
)
_MARKDOWN_SPECIAL = re.compile(r"[\\`*_{}\[\]<>|]")


def _positive(value: str) -> int:
    number = int(value)
    if not 0 < number < 2**63:
        raise argparse.ArgumentTypeError("must be a positive integer below 2^63")
    return number


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="workflow-audit", description="Audit local agent telemetry."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    settings = argparse.ArgumentParser(add_help=False)
    settings.add_argument("--overlay", type=Path)
    settings.add_argument("--data-dir", type=Path)

    startup = commands.add_parser(
        "startup", parents=[settings], help="Measure the configured startup inputs"
    )
    startup.add_argument("--format", choices=("md", "json"), default="md")

    dashboard = commands.add_parser(
        "dashboard-view", parents=[settings], help="Read dashboard JSON"
    )
    dashboard.add_argument("--window", choices=db.WINDOWS, default="30d")
    dashboard.add_argument("--end-ms", type=_positive)
    for name in ("project", "harness", "model", "focus", "root"):
        dashboard.add_argument(f"--{name}")
    view = dashboard.add_mutually_exclusive_group()
    view.add_argument("--tab", choices=_TABS)
    view.add_argument("--thread")
    return parser


def _encode(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _md(value: object) -> str:
    return _MARKDOWN_SPECIAL.sub(
        lambda match: "\\" + match[0], " ".join(str(value).split())
    )


def _table(
    rows: Iterable[Iterable[object]],
    headers: Iterable[str],
    *,
    numeric: tuple[int, ...] = (),
) -> str:
    def line(cells: Iterable[str]) -> str:
        return "| " + " | ".join(cells) + " |"

    body = [line(map(_md, row)) for row in rows]
    if not body:
        return "No startup harnesses configured."
    labels = tuple(headers)
    divider = line("---:" if i in numeric else "---" for i in range(len(labels)))
    return "\n".join([line(labels), divider, *body])


def _startup_markdown(rows: list[dict[str, object]]) -> str:
    columns = {
        "harness": "Harness",
        "instructionChars": "Instruction chars",
        "skillFrontmatterChars": "Skill frontmatter chars",
        "mcpToolCount": "MCP tools",
        "mcpSchemaTokensEst": "MCP schema tokens (est.)",
    }

    def cells(row: dict[str, object]) -> list[object]:
        detail = row["detail"]
        assert isinstance(detail, dict)
        budget = "Exceeded" if row["overBudget"] else "Within measured limits"
        if not detail["mcpInventoryComplete"]:
            budget += " (partial MCP inventory)"
        return [*(row[key] for key in columns), budget]

    return _table(
        map(cells, rows),
        (*columns.values(), "Budget"),
        numeric=(1, 2, 3, 4),
    )


def _tab(
    tab: str, scope: db.Scope, settings: Settings, focus: str | None, root: str | None
):
    overlay = settings.overlay_dir
    with db.read_database(settings.data_dir) as store:
        loaders = {
            "filters": lambda: db.filters(store, scope, settings.data_dir, overlay),
            "reviews": lambda: reviews.load(store, scope, overlay),
            "context": lambda: context.load(store, scope, overlay, focus),
            "worktrees": lambda: worktrees.load(
                store, scope, overlay, settings.overlay.worktree_zombie_hours
            ),
            "files": lambda: files.load(store, scope, overlay),
            "compare": lambda: compare.load(store, scope, overlay),
            "graph": lambda: graph.load(store, scope, overlay, root),
        }
        return loaders[tab]()


def _dashboard_view(args: argparse.Namespace) -> object:
    tab = args.tab or "all"
    settings = load_settings(args.overlay, args.data_dir)
    filters = {"project": args.project, "harness": args.harness, "model": args.model}
    time_options = {} if args.end_ms is None else {"end_ms": args.end_ms}
    scope = db.Scope(args.window, **filters, **time_options)
    try:
        if args.thread is not None:
            with db.read_database(settings.data_dir) as store:
                return flythrough.load(
                    store, settings.data_dir, settings.overlay_dir, args.thread
                )
        params = (scope, settings, args.focus, args.root)
        if tab != "all":
            return _tab(tab, *params)
        # The three expensive tabs can query the store in parallel at the same cutoff.
        with ProcessPoolExecutor(max_workers=3) as pool:
            jobs = {
                key: pool.submit(_tab, key, *params)
                for key in ("compare", "context", "files")
            }
            result = {key: _tab(key, *params) for key in _TABS[:-1] if key not in jobs}
            return result | {key: job.result() for key, job in jobs.items()}
    except db.StoreUnavailable as error:
        return {"unavailable": {str(error): True}}


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "dashboard-view":
            print(_encode(_dashboard_view(args)))
        else:
            settings = load_settings(args.overlay, args.data_dir)
            rows = [audit.to_wire() for audit in measure_startup(settings)]
            if args.format == "json":
                print(_encode({"startupAudits": rows}))
            else:
                print(_startup_markdown(rows))
    except (OSError, sqlite3.Error, TypeError, ValueError) as error:
        parser.exit(1, f"workflow-audit: {error}\n")
    return 0
