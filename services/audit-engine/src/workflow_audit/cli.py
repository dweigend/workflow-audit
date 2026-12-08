import argparse
import re
import sqlite3
import time
from pathlib import Path

from jsonschema.exceptions import ValidationError as SchemaError
from workflow_audit_contracts import OrchestrationTree

from .analysis import analyze
from .config import Settings, load_settings
from .graphs import COMPACT_MERMAID_MAX_BYTES, compact_mermaid
from .ingest import read_snapshot
from .startup import measure_startup
from .store import encode, new_run, stored_mermaid, write_run

_WINDOW_MS = {"h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
_MARKDOWN_SPECIAL = re.compile(r"[\\`*_{}\[\]<>|]")


def _options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--overlay", type=Path)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--profile", help="Policy profile ID")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="workflow-audit", description="Audit local agent telemetry."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run", help="Analyze a window and publish audit.sqlite results"
    )
    _options(run)
    run.add_argument(
        "--window", help="Positive number of hours, days or weeks (default 7d)"
    )
    run.add_argument("--format", choices=("md", "json"), default="md")
    startup = commands.add_parser(
        "startup", help="Measure the configured startup inputs"
    )
    _options(startup)
    startup.add_argument("--format", choices=("md", "json"), default="md")
    thread = commands.add_parser("thread", help="Export a thread graph")
    _options(thread)
    thread.add_argument("id", metavar="ID")
    thread.add_argument("--mermaid", action="store_true", required=True)
    return parser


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


def _startup_markdown(rows: list[dict[str, object]]) -> str:
    if not rows:
        return "No startup harnesses configured."
    lines = [
        "| Harness | Instruction chars | Skill frontmatter chars | MCP tools | MCP schema tokens (est.) | Budget |",
        "| --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for row in rows:
        metrics = [
            _md(row[key])
            for key in (
                "harness",
                "instructionChars",
                "skillFrontmatterChars",
                "mcpToolCount",
                "mcpSchemaTokensEst",
            )
        ]
        detail = row["detail"]
        assert isinstance(detail, dict)
        budget = "Exceeded" if row["overBudget"] else "Within measured limits"
        if not detail["mcpInventoryComplete"]:
            budget += " (partial MCP inventory)"
        lines.append("| " + " | ".join([*metrics, budget]) + " |")
    return "\n".join(lines)


def _markdown(report: dict[str, object]) -> str:
    lines = [
        "# Workflow audit",
        "",
        f"{report['threadCount']} threads and {report['findingCount']} findings.",
        "",
        "## Findings",
        "",
    ]
    findings = report["findings"]
    assert isinstance(findings, list)
    for finding in findings:
        lines.append(
            f"- **{_md(finding['severity'])} · {_md(finding['ruleId'])}** "
            f"({_md(finding['threadId'])}) {_md(finding['message'])}"
        )
    if not findings:
        lines.append("No findings in this window.")
    outliers = report["outlierThreadIds"]
    assert isinstance(outliers, list)
    if outliers:
        lines.extend(
            ["", "## Ranked outliers", "", *[f"- {_md(item)}" for item in outliers]]
        )
    startup = report["startupAudits"]
    assert isinstance(startup, list)
    lines.extend(["", "## Startup", "", _startup_markdown(startup)])
    return "\n".join(lines)


def _thread(settings: Settings, thread_id: str) -> str:
    if (
        mermaid := stored_mermaid(settings.data_dir / "audit.sqlite", thread_id)
    ) is not None:
        return mermaid
    now = _now_ms()
    snapshot = read_snapshot(
        settings.data_dir / "ingest.sqlite", 0, now, thread_id=thread_id
    )
    analysis = analyze(snapshot, settings, 0, now)
    graphs = analysis.graphs.get(thread_id)
    if not graphs:
        raise ValueError(f"No telemetry for thread {thread_id!r}")
    graph = graphs[-1]
    return compact_mermaid(
        graph.graph if isinstance(graph, OrchestrationTree) else graph.to_graph()
    )


def _run(args: argparse.Namespace, settings: Settings) -> str:
    now = _now_ms()
    start = max(0, now - _duration(args.window or settings.overlay.window))
    snapshot = read_snapshot(settings.data_dir / "ingest.sqlite", start, now)
    analysis = analyze(snapshot, settings, start, now)
    startup = measure_startup(settings)
    report = write_run(
        new_run(now, start, now, _now_ms()), analysis, startup, snapshot, settings
    )
    return encode(report) if args.format == "json" else _markdown(report)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        settings = load_settings(args.overlay, args.data_dir, args.profile)
        if args.command == "thread":
            mermaid = _thread(settings, args.id)
            end = "\n" if len(mermaid.encode()) < COMPACT_MERMAID_MAX_BYTES else ""
            print(mermaid, end=end)
        elif args.command == "startup":
            rows = [audit.to_wire() for audit in measure_startup(settings)]
            print(
                encode({"startupAudits": rows})
                if args.format == "json"
                else _startup_markdown(rows)
            )
        else:
            print(_run(args, settings))
    except (OSError, sqlite3.Error, TypeError, ValueError, SchemaError) as error:
        parser.exit(1, f"workflow-audit: {error}\n")
    return 0
