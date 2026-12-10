import argparse
import json
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from itertools import islice
from math import isfinite
from pathlib import Path

from jsonschema.exceptions import ValidationError as SchemaError
from workflow_audit_contracts import OrchestrationTree

from . import insights_db, insights_metrics, queries
from .analysis import analyze
from .config import DEFAULT_TOP, RUNNERS, TASKS, Settings, load_settings
from .diagnosis import diagnose
from .flythrough import DEFAULT_LIMIT as FLYTHROUGH_LIMIT
from .flythrough import markdown as flythrough_markdown
from .flythrough import read_flythrough
from .graphs import COMPACT_MERMAID_MAX_BYTES, compact_mermaid
from .ingest import read_snapshot
from .insights_forensics import dashboard_forensics, forensics
from .startup import measure_startup
from .store import encode, new_run, stored_mermaid, write_run

_INSIGHTS = {
    "carry-cost": (
        "Estimate tool-result carry cost and context growth",
        insights_metrics.carry_cost,
    ),
    "churn": (
        "Measure code bursts, complexity and file stability",
        insights_metrics.churn,
    ),
    "worktrees": (
        "Compare worktree use with overlapping writers",
        insights_metrics.worktrees,
    ),
    "review-amp": (
        "Measure T3 review amplification by role and model pair",
        insights_metrics.review_amp,
    ),
    "hotspots": ("Rank proven rework and verification gaps", None),
    "attribution": (
        "Compare symptoms and provenance across cohorts",
        insights_metrics.attribution,
    ),
    "forensics": ("Trace symptom episodes for a T3 or native thread", None),
}

_WINDOW_MS = {"h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
_COLUMN_BREAK = re.compile(r"(?<!^)(?=[A-Z][a-z])")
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

    def add(
        name: str,
        *parents: argparse.ArgumentParser,
        example: str | None = None,
    ) -> argparse.ArgumentParser:
        help_text, _ = _COMMANDS[name]
        return commands.add_parser(
            name,
            parents=parents,
            help=help_text,
            description=help_text if example else None,
            epilog=f"Example: workflow-audit {example} --format json"
            if example
            else None,
        )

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
    flythrough = add("flythrough", settings, example="flythrough THREAD_ID")
    flythrough.add_argument("id", metavar="THREAD_ID")
    flythrough.add_argument(
        "--search", help="SQLite FTS5 query over titles and excerpts"
    )
    flythrough.add_argument("--limit", type=_positive, default=FLYTHROUGH_LIMIT)
    flythrough.add_argument("--format", choices=("json", "markdown"), default="json")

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

    insights = _parent()
    insights.add_argument(
        "--window", default="30d", help="Lookback window (default 30d)"
    )
    insights.add_argument("--project", help="Project key")
    insights = _parent(insights, harness)
    insights.add_argument("--model", help="Last observed LLM model in the window")
    insights.add_argument(
        "--source",
        choices=("auto", "t3", "native", "all"),
        default="auto",
        help="Auto uses active native telemetry with linked T3 metadata when available",
    )
    insights.add_argument(
        "--limit", type=_positive, default=10, help="Maximum rows per ranking"
    )
    for name in _INSIGHTS:
        positional = " THREAD_ID" if name == "forensics" else ""
        insight = add(name, settings, markdown, insights, example=name + positional)
        if name == "hotspots":
            insight.add_argument(
                "--by",
                choices=("file", "skill", "project", "model", "pair"),
                default="file",
            )
        elif name == "forensics":
            insight.add_argument("id", metavar="THREAD_ID")
            insight.add_argument(
                "--include-edges",
                action="store_true",
                help="Include dependency edges in Markdown",
            )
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


def _insight_cell(key: str, value: object) -> object:
    if value is None:
        return "—"
    if key == "modelRates" and isinstance(value, list):
        return ", ".join(
            f"{item['model']} ({item['affectedThreads']}/{item['observedThreads']})"
            for item in value
        )
    if isinstance(value, list):
        return ", ".join(map(str, value))
    return value


def _short_markdown(value: object, max_bytes: int) -> str:
    escaped = _md(value)
    encoded = escaped.encode()
    if len(encoded) <= max_bytes:
        return escaped
    return encoded[: max_bytes - 3].decode(errors="ignore").rstrip("\\") + "…"


def _episode_markdown(episode: insights_db.Row) -> list[str]:
    name = str(episode["mode"]).replace("_", " ")
    primary = episode["primaryFile"] or episode["primaryTool"]
    title = f"### {_md(name)}"
    if primary:
        title += f" · {_short_markdown(primary, 84)}"
    point = episode["primaryTurningPoint"]
    assert isinstance(point, dict)
    turning = _short_markdown(point["spanId"], 16)
    detail = (
        f"{_md(episode['causeDomain'])} · {episode['evidenceLevel']} · "
        f"{episode['eventCount']} events · Turning point {turning}"
    )
    lines = [title, detail, ""]
    steps, references = _rows(episode, "backwardSlice"), _rows(episode, "evidenceRefs")
    evidence = {item["spanId"] for item in references}
    selected = {i for i, step in enumerate(steps) if step["spanId"] in evidence}
    recent = (i for i in reversed(range(len(steps))) if i not in selected)
    selected.update(islice(recent, max(0, 4 - len(selected))))
    for i in sorted(selected):
        step = steps[i]
        files = step["files"]
        assert isinstance(files, list)
        details = ", ".join(_short_markdown(path, 26) for path in files[:3])
        if len(files) > 3:
            details += f" (+{len(files) - 3} more)"
        tool = step["tool"] or step["model"]
        event = _short_markdown(step["kind"], 24)
        if tool:
            event += f" / {_short_markdown(tool, 24)}"
        line = f"- {event} · {_short_markdown(step['spanId'], 16)}"
        lines.append(f"{line} · {details}" if details else line)
    if len(steps) > len(selected):
        lines.append(f"- {len(steps) - len(selected)} more steps available in JSON.")
    return [*lines, ""]


def _insight_markdown(command: str, report: insights_db.Row) -> str:
    lines = [f"# {command.replace('-', ' ').title()}"]
    for key, value in report.items():
        label = _COLUMN_BREAK.sub(" ", key)
        if not isinstance(value, list):
            if value is not None:
                lines.extend(["", f"**{label}** {_md(value)}"])
            continue
        lines.extend(_section(label[0].upper() + label[1:]))
        if not value:
            lines.append("No observed evidence.")
        elif key == "episodes":
            for episode in value:
                lines.extend(_episode_markdown(episode))
        else:
            keys = tuple(dict.fromkeys(column for row in value for column in row))
            rows = (
                [_insight_cell(column, row.get(column)) for column in keys]
                for row in value
            )
            lines.append(
                _table(rows, (_COLUMN_BREAK.sub(" ", column) for column in keys))
            )
    return "\n".join(lines)


def _insight(args: argparse.Namespace, settings: Settings) -> insights_db.Row:
    end = _now_ms()
    scope = insights_db.Scope(
        max(0, end - _duration(args.window)),
        end,
        args.source,
        args.project,
        args.harness,
        args.model,
        args.limit,
    )
    with queries.read_database(settings.data_dir / "ingest.sqlite") as db:
        insights_db.prepare(db, scope, settings.overlay_dir)
        if args.command == "hotspots":
            report = insights_metrics.hotspots(db, scope, args.by)
        elif args.command == "forensics":
            report = forensics(
                db,
                scope,
                args.id,
                settings.overlay.rules.oversized_tool_output_tokens,
                include_edges=args.format == "json" or args.include_edges,
            )
        else:
            _, metric = _INSIGHTS[args.command]
            assert metric is not None
            report = metric(db, scope)
    return {
        "source": scope.source,
        "windowStartMs": scope.start_ms,
        "windowEndMs": scope.end_ms,
        "profile": settings.profile.profile_id,
        **report,
    }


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
            value = None
            if sessions:
                value = dashboard_forensics(db, scope, sessions[0])
                transcript = read_flythrough(data_dir, args.thread, ingest=db)
                value["flythrough"] = {
                    "localSidecar": transcript["localSidecar"],
                    "items": transcript["items"],
                }
        else:
            value = insights_metrics.dashboard_insights(
                db,
                scope,
                sessions,
                aliases,
                all_time=all_time,
                overlay=overlay,
                data_dir=data_dir,
            )
    return encode(value)


def _startup(args: argparse.Namespace, settings: Settings) -> insights_db.Row:
    return {"startupAudits": [audit.to_wire() for audit in measure_startup(settings)]}


def _flythrough(args: argparse.Namespace, settings: Settings) -> str:
    report = read_flythrough(
        settings.data_dir, args.id, query=args.search, limit=args.limit
    )
    return encode(report) if args.format == "json" else flythrough_markdown(report)


type Command = Callable[[argparse.Namespace, Settings], str | insights_db.Row]

_COMMANDS: dict[str, tuple[str, Command | None]] = {
    "run": ("Analyze a window and publish audit.sqlite results", _run),
    "startup": ("Measure the configured startup inputs", _startup),
    "thread": ("Export a thread graph", _thread),
    "flythrough": ("Read excerpts from the local transcript sidecar", _flythrough),
    "summary": ("Show a completed audit run", _query),
    "outliers": ("Rank threads by observed waste and friction", _query),
    "findings": ("Filter findings from the latest audit run", _query),
    "diagnose": ("Diagnose selected threads with a local agent", _query),
    **{name: (label, _insight) for name, (label, _) in _INSIGHTS.items()},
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
    if command in _INSIGHTS:
        return _insight_markdown(command, report)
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
