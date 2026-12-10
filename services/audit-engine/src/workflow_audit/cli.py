import argparse
import json
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from math import isfinite
from pathlib import Path

from jsonschema.exceptions import ValidationError as SchemaError
from workflow_audit_contracts import OrchestrationTree

from . import insights_db, insights_metrics, queries
from .analysis import analyze
from .config import DEFAULT_TOP, RUNNERS, TASKS, Settings, load_settings
from .diagnosis import diagnose
from .graphs import COMPACT_MERMAID_MAX_BYTES, compact_mermaid
from .ingest import read_snapshot
from .insights_forensics import dashboard_forensics
from .startup import measure_startup
from .store import encode, new_run, stored_mermaid, write_run

_WINDOW_MS = {"h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
_MARKDOWN_SPECIAL = re.compile(r"[\\`*_{}\[\]<>|]")


def _positive(value: str) -> int:
    number = int(value)
    if not 0 < number < 2**63:
        raise argparse.ArgumentTypeError("must be a positive integer below 2^63")
    return number


def _score(value: str) -> float:
    score = float(value)
    if not isfinite(score) or score < 0:
        raise argparse.ArgumentTypeError("must be a finite nonnegative number")
    return score


def _parent(*parents: argparse.ArgumentParser) -> argparse.ArgumentParser:
    return argparse.ArgumentParser(add_help=False, parents=parents)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="workflow-audit", description="Audit local agent telemetry."
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, *parents: argparse.ArgumentParser) -> argparse.ArgumentParser:
        help_text, _ = _COMMANDS[name]
        return commands.add_parser(name, parents=parents, help=help_text)

    settings = _parent()
    settings.add_argument("--overlay", type=Path)
    settings.add_argument("--data-dir", type=Path)
    settings.add_argument("--profile", help="Policy profile ID")
    legacy = _parent()
    legacy.add_argument("--format", choices=("md", "json"), default="md")
    markdown = _parent()
    markdown.add_argument("--format", choices=("json", "markdown"), default="markdown")

    window = _parent()
    window.add_argument(
        "--window", help="Positive number of hours, days or weeks (default 7d)"
    )
    add("run", settings, window, legacy)
    add("startup", settings, legacy)
    thread = add("thread", settings)
    thread.add_argument("id", metavar="ID")
    thread.add_argument("--mermaid", action="store_true", required=True)

    harness, model = _parent(), _parent()
    harness.add_argument("--harness")
    model.add_argument("--model")
    summary, ranking, findings, diagnosis = (_parent() for _ in range(4))
    summary.add_argument("--run-id")
    ranking.add_argument("--limit", type=_positive, default=10)
    outliers = _parent(ranking, harness)
    outliers.add_argument("--min-score", type=_score, default=0.0)
    findings.add_argument("--thread")
    findings.add_argument("--rule")
    findings.add_argument("--severity", choices=("info", "warning", "error"))
    findings.add_argument("--tier", type=int, choices=(0, 1, 2))
    findings.add_argument("--limit", type=_positive, default=50)
    target = diagnosis.add_mutually_exclusive_group(required=True)
    target.add_argument("--thread")
    target.add_argument("--top", nargs="?", const=DEFAULT_TOP, type=_positive)
    diagnosis.add_argument("--task", choices=TASKS, default="triage")
    diagnosis.add_argument("--runner", choices=RUNNERS)
    diagnosis = _parent(diagnosis, model)
    diagnosis.add_argument("--effort")
    diagnosis.add_argument("--max-pruned-chars", type=_positive)
    diagnosis.add_argument("--dry-run", action="store_true")
    diagnosis.add_argument("--force", action="store_true")
    for name, options in zip(
        ("summary", "outliers", "findings", "diagnose"),
        (summary, outliers, findings, diagnosis),
        strict=True,
    ):
        add(name, options, settings, markdown)

    dashboard_options = _parent()
    dashboard_options.add_argument(
        "--window", choices=("7d", "30d", "90d", "all"), default="30d"
    )
    dashboard_options.add_argument("--end-ms", type=_positive)
    dashboard_options.add_argument("--project")
    dashboard = add("dashboard-view", settings, dashboard_options, harness, model)
    view = dashboard.add_mutually_exclusive_group()
    view.add_argument("--thread")
    view.add_argument("--fixture-stdin", action="store_true")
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


def _section(title: str, *body: str) -> list[str]:
    return ["", f"## {title}", "", *body]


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


def _counts(report: dict[str, object]) -> str:
    return f"{report['threadCount']} threads and {report['findingCount']} findings."


def _markdown(report: dict[str, object]) -> str:
    findings = [_finding_line(finding) for finding in _rows(report, "findings")]
    lines = ["# Workflow audit", "", _counts(report)]
    lines.extend(_section("Findings", *(findings or ["No findings in this window."])))
    outliers = report["outlierThreadIds"]
    assert isinstance(outliers, list)
    if outliers:
        lines.extend(
            _section("Ranked outliers", *(f"- {_md(item)}" for item in outliers))
        )
    lines.extend(_section("Startup", _startup_markdown(_rows(report, "startupAudits"))))
    return "\n".join(lines)


def _rows(report: dict[str, object], key: str) -> list[dict[str, object]]:
    rows = report[key]
    assert isinstance(rows, list)
    return rows


def _finding_line(finding: dict[str, object], tier_prefix: str = "") -> str:
    return (
        f"- **{_md(finding['severity'])} · {_md(finding['ruleId'])}** "
        f"({tier_prefix}{_md(finding['threadId'])}) {_md(finding['message'])}"
    )


def _diagnosis_sections(report: dict[str, object]) -> Iterable[str]:
    yield ""
    yield f"Task {_md(report['task'])} · {_md(report['runner'])} · {_md(report['model'])}"
    threads = _rows(report, "threads")
    if not threads:
        yield from ("", "No qualifying threads.")
    for item in threads:
        yield from _section(_md(item["threadId"]), str(item["status"]))
        if "estimatedTokens" in item:
            yield f"Estimated packet tokens: {item['estimatedTokens']}"
        if "evidencePacket" in item:
            yield from ("", "    " + encode(item["evidencePacket"]))
        if "findings" in item:
            for finding in _rows(item, "findings"):
                yield _finding_line(finding, f"tier {report['tier']}, ")


_OUTLIER_COLUMNS = {
    "threadId": "Thread",
    "harness": "Harness",
    "outlierScore": "Score",
    "totalTokens": "Tokens",
    "wasteTokensEst": "Est. waste",
    "loopCount": "Loops",
}
_SUMMARY_TABLES = (
    (
        "Findings",
        "findingsByRuleAndSeverity",
        {"ruleId": "Rule", "severity": "Severity", "count": "Count"},
    ),
    ("Outliers", "outliers", _OUTLIER_COLUMNS),
    (
        "Startup",
        "startupAudits",
        {
            "harness": "Harness",
            "instructionChars": "Instruction chars",
            "mcpSchemaTokensEst": "Est. MCP tokens",
            "overBudget": "Over budget",
        },
    ),
)


def _query_table(report: insights_db.Row, key: str, columns: dict[str, str]) -> str:
    rows = ([row[column] for column in columns] for row in _rows(report, key))
    return _table(rows, columns.values())


def _query_markdown(command: str, report: dict[str, object]) -> str:
    lines = [f"# {command.title()}", "", f"Run `{_md(report['runId'])}`"]
    if command == "diagnose":
        lines.extend(_diagnosis_sections(report))
    elif command == "findings":
        lines.append("")
        for row in _rows(report, "findings"):
            finding = row["finding"]
            assert isinstance(finding, dict)
            lines.append(_finding_line(finding, f"tier {row['tier']}, "))
        if not report["findings"]:
            lines.append("No matching findings.")
    elif command == "outliers":
        lines.extend(["", _query_table(report, "outliers", _OUTLIER_COLUMNS)])
    else:
        lines.extend(["", _counts(report)])
        for title, key, columns in _SUMMARY_TABLES:
            lines.extend(_section(title, _query_table(report, key, columns)))
    return "\n".join(lines)


def _query(args: argparse.Namespace, settings: Settings) -> insights_db.Row:
    if args.command == "diagnose":
        options = settings.overlay.llm.resolve(
            args.task,
            runner=args.runner,
            model=args.model,
            effort=args.effort,
            max_pruned_chars=args.max_pruned_chars,
        )
        return diagnose(
            settings,
            options,
            args.task,
            thread_id=args.thread,
            top=args.top,
            dry_run=args.dry_run,
            force=args.force,
        )
    with queries.read_database(settings.data_dir / "audit.sqlite") as db:
        run = queries.completed_run(db, getattr(args, "run_id", None))
        if args.command == "summary":
            return queries.summary(db, run)
        if args.command == "outliers":
            rows = queries.outliers(
                db,
                run.id,
                limit=args.limit,
                harness=args.harness,
                min_score=args.min_score,
            )
        else:
            rows = queries.findings(
                db,
                run.id,
                thread_id=args.thread,
                rule=args.rule,
                severity=args.severity,
                tier=args.tier,
                limit=args.limit,
            )
    return {"runId": run.id, args.command: rows}


def _thread(args: argparse.Namespace, settings: Settings) -> str:
    thread_id = args.id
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


def _run(args: argparse.Namespace, settings: Settings) -> insights_db.Row:
    now = _now_ms()
    start = max(0, now - _duration(args.window or settings.overlay.window))
    snapshot = read_snapshot(settings.data_dir / "ingest.sqlite", start, now)
    analysis = analyze(snapshot, settings, start, now)
    startup = measure_startup(settings)
    return write_run(
        new_run(now, start, now, _now_ms()), analysis, startup, snapshot, settings
    )


def _dashboard_view(args: argparse.Namespace) -> str:
    if args.fixture_stdin:
        return encode(insights_metrics.dashboard_fixture(json.load(sys.stdin)))
    data_dir, overlay = args.data_dir, args.overlay
    if data_dir is None or overlay is None:
        settings = load_settings(overlay, data_dir, args.profile)
        data_dir, overlay = settings.data_dir, settings.overlay_dir
    path = data_dir / "ingest.sqlite"
    if not path.is_file():
        return encode({"reason": "no local ingest store found"})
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
            db = stack.enter_context(queries.read_database(path))
            version = db.execute(
                "SELECT value FROM schema_meta WHERE key='schema_version'"
            ).fetchone()
        except (OSError, sqlite3.Error):
            return encode({"reason": "local ingest store could not be read"})
        if version is None or version[0] != "1":
            return encode({"reason": "unsupported local ingest schema"})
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
    return encode(value)


def _startup(args: argparse.Namespace, settings: Settings) -> insights_db.Row:
    return {"startupAudits": [audit.to_wire() for audit in measure_startup(settings)]}


type Command = Callable[[argparse.Namespace, Settings], str | insights_db.Row]

_COMMANDS: dict[str, tuple[str, Command | None]] = {
    "run": ("Analyze a window and publish audit.sqlite results", _run),
    "startup": ("Measure the configured startup inputs", _startup),
    "thread": ("Export a thread graph", _thread),
    "summary": ("Show a completed audit run", _query),
    "outliers": ("Rank threads by observed waste and friction", _query),
    "findings": ("Filter findings from the latest audit run", _query),
    "diagnose": ("Diagnose selected threads with a local agent", _query),
    "dashboard-view": ("Read Stage 1.5 dashboard JSON", None),
}


def _render(args: argparse.Namespace, report: insights_db.Row) -> str:
    command = args.command
    if args.format == "json":
        return encode(report)
    if command == "run":
        return _markdown(report)
    if command == "startup":
        return _startup_markdown(_rows(report, "startupAudits"))
    return _query_markdown(command, report)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        _, command = _COMMANDS[args.command]
        if command is None:
            print(_dashboard_view(args))
            return 0
        settings = load_settings(args.overlay, args.data_dir, args.profile)
        result = command(args, settings)
        if isinstance(result, str):
            end = "\n" if len(result.encode()) < COMPACT_MERMAID_MAX_BYTES else ""
            print(result, end=end)
        else:
            print(_render(args, result))
    except (OSError, sqlite3.Error, TypeError, ValueError, SchemaError) as error:
        parser.exit(1, f"workflow-audit: {error}\n")
    return 0
