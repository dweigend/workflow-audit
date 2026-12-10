import argparse
import json
import re
import sqlite3
import sys
import time
from collections.abc import Iterable
from contextlib import ExitStack
from pathlib import Path

from . import insights_db, insights_metrics
from .config import load_settings
from .insights_forensics import dashboard_forensics
from .startup import measure_startup

_WINDOW_MS = {"h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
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
        "dashboard-view", parents=[settings], help="Read Stage 1.5 dashboard JSON"
    )
    dashboard.add_argument(
        "--window", choices=("7d", "30d", "90d", "all"), default="30d"
    )
    dashboard.add_argument("--end-ms", type=_positive)
    dashboard.add_argument("--project")
    dashboard.add_argument("--harness")
    dashboard.add_argument("--model")
    view = dashboard.add_mutually_exclusive_group()
    view.add_argument("--thread")
    view.add_argument("--fixture-stdin", action="store_true")
    return parser


def _encode(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _duration(value: str) -> int:
    match = re.fullmatch(r"([1-9][0-9]{0,8})([hdw])", value)
    if match is None:
        raise ValueError("Window must be a positive duration such as 12h, 7d or 2w")
    return int(match[1]) * _WINDOW_MS[match[2]]


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _md(value: object) -> str:
    return _MARKDOWN_SPECIAL.sub(
        lambda match: "\\" + match[0], " ".join(str(value).split())
    )


def _table(
    rows: Iterable[Iterable[object]],
    headers: Iterable[str],
    *,
    empty: str = "None.",
    numeric: tuple[int, ...] = (),
) -> str:
    def line(cells: Iterable[str]) -> str:
        return "| " + " | ".join(cells) + " |"

    body = [line(map(_md, row)) for row in rows]
    if not body:
        return empty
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
        empty="No startup harnesses configured.",
        numeric=(1, 2, 3, 4),
    )


def _dashboard_view(args: argparse.Namespace) -> str:
    if args.fixture_stdin:
        return _encode(insights_metrics.dashboard_fixture(json.load(sys.stdin)))
    data_dir, overlay = args.data_dir, args.overlay
    if data_dir is None or overlay is None:
        settings = load_settings(overlay, data_dir)
        data_dir, overlay = settings.data_dir, settings.overlay_dir
    path = data_dir / "ingest.sqlite"
    if not path.is_file():
        return _encode({"reason": "no local ingest store found"})
    end = args.end_ms if args.end_ms is not None else _now_ms()
    all_time = args.window == "all" or args.thread is not None
    scope = insights_db.Scope(
        0 if all_time else end - _duration(args.window),
        end,
        project=args.project,
        harness=args.harness,
        model=args.model,
    )
    with ExitStack() as stack:
        try:
            db = stack.enter_context(insights_db.read_database(path))
            version = db.execute(
                "SELECT value FROM schema_meta WHERE key='schema_version'"
            ).fetchone()
        except (OSError, sqlite3.Error):
            return _encode({"reason": "local ingest store could not be read"})
        if version is None or version[0] != "1":
            return _encode({"reason": "unsupported local ingest schema"})
        sessions, aliases = insights_db.dashboard_sessions(
            db, scope, overlay, args.thread
        )
        if args.thread is not None:
            value = dashboard_forensics(db, scope, sessions[0]) if sessions else None
        else:
            value = insights_metrics.dashboard_insights(
                db,
                scope,
                sessions,
                aliases,
                all_time=all_time,
            )
    return _encode(value)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "dashboard-view":
            print(_dashboard_view(args))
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
