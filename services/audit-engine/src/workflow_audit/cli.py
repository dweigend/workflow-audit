import argparse
import json
import re
import sqlite3
from collections.abc import Iterable
from pathlib import Path

from . import db
from .config import load_settings
from .startup import measure_startup
from .tabs import context, files, reviews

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


def _dashboard_view(args: argparse.Namespace) -> object:
    tab = args.tab or "all"
    if args.thread is not None:
        raise ValueError("dashboard-view --thread is not implemented yet")
    if tab not in ("filters", "reviews", "context", "files"):
        raise ValueError(f"dashboard-view --tab {tab} is not implemented yet")

    settings = load_settings(args.overlay, args.data_dir)
    filters = {"project": args.project, "harness": args.harness, "model": args.model}
    time_options = {} if args.end_ms is None else {"end_ms": args.end_ms}
    scope = db.Scope(args.window, **filters, **time_options)
    try:
        with db.read_database(settings.data_dir) as store:
            if tab == "filters":
                return db.filters(store, scope, settings.data_dir, settings.overlay_dir)
            if tab == "context":
                return context.load(store, scope, settings.overlay_dir, args.focus)
            if tab == "files":
                return files.load(store, scope, settings.overlay_dir)
            return reviews.load(store, scope, settings.overlay_dir)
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
