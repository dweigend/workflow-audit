import argparse
import json
import re
import sqlite3
import sys
import time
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
from .insights_forensics import dashboard_forensics, forensics
from .startup import measure_startup
from .store import encode, new_run, stored_mermaid, write_run

_INSIGHTS = {
    "carry-cost": "Estimate tool-result carry cost and context growth",
    "churn": "Measure code bursts, complexity and file stability",
    "worktrees": "Compare worktree use with overlapping writers",
    "review-amp": "Measure T3 review amplification by role and model pair",
    "hotspots": "Rank proven rework and verification gaps",
    "attribution": "Compare symptoms and provenance across cohorts",
    "forensics": "Trace symptom episodes for a T3 or native thread",
}

_INSIGHT_METRICS = {
    "carry-cost": insights_metrics.carry_cost,
    "churn": insights_metrics.churn,
    "worktrees": insights_metrics.worktrees,
    "review-amp": insights_metrics.review_amp,
    "attribution": insights_metrics.attribution,
}

_WINDOW_MS = {"h": 3_600_000, "d": 86_400_000, "w": 604_800_000}
_MARKDOWN_SPECIAL = re.compile(r"[\\`*_{}\[\]<>|]")


def _options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--overlay", type=Path)
    parser.add_argument("--data-dir", type=Path)
    parser.add_argument("--profile", help="Policy profile ID")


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

    summary = commands.add_parser("summary", help="Show a completed audit run")
    summary.add_argument("--run-id")
    outliers = commands.add_parser(
        "outliers", help="Rank threads by observed waste and friction"
    )
    outliers.add_argument("--limit", type=_positive, default=10)
    outliers.add_argument("--harness")
    outliers.add_argument("--min-score", type=_score, default=0.0)
    findings = commands.add_parser(
        "findings", help="Filter findings from the latest audit run"
    )
    findings.add_argument("--thread")
    findings.add_argument("--rule")
    findings.add_argument("--severity", choices=("info", "warning", "error"))
    findings.add_argument("--tier", type=int, choices=(0, 1, 2))
    findings.add_argument("--limit", type=_positive, default=50)
    diagnosis = commands.add_parser(
        "diagnose", help="Diagnose selected threads with a local agent"
    )
    target = diagnosis.add_mutually_exclusive_group(required=True)
    target.add_argument("--thread")
    target.add_argument("--top", nargs="?", const=DEFAULT_TOP, type=_positive)
    diagnosis.add_argument("--task", choices=TASKS, default="triage")
    diagnosis.add_argument("--runner", choices=RUNNERS)
    diagnosis.add_argument("--model")
    diagnosis.add_argument("--effort")
    diagnosis.add_argument("--max-pruned-chars", type=_positive)
    diagnosis.add_argument("--dry-run", action="store_true")
    diagnosis.add_argument("--force", action="store_true")
    for command in (summary, outliers, findings, diagnosis):
        _options(command)
        command.add_argument(
            "--format", choices=("json", "markdown"), default="markdown"
        )
    for name, help_text in _INSIGHTS.items():
        insight = commands.add_parser(
            name,
            help=help_text,
            description=help_text,
            epilog=f"Example: workflow-audit {name}{' THREAD_ID' if name == 'forensics' else ''} --format json",
        )
        _options(insight)
        insight.add_argument(
            "--format", choices=("json", "markdown"), default="markdown"
        )
        insight.add_argument(
            "--window", default="30d", help="Lookback window (default 30d)"
        )
        insight.add_argument("--project", help="Project key")
        insight.add_argument("--harness")
        insight.add_argument("--model", help="Last observed LLM model in the window")
        insight.add_argument(
            "--source",
            choices=("auto", "t3", "native", "all"),
            default="auto",
            help="Auto uses active native telemetry with linked T3 metadata when available",
        )
        insight.add_argument(
            "--limit", type=_positive, default=10, help="Maximum rows per ranking"
        )
        if name == "hotspots":
            insight.add_argument(
                "--by",
                choices=("file", "skill", "project", "model", "pair"),
                default="file",
            )
        if name == "forensics":
            insight.add_argument("id", metavar="THREAD_ID")
            insight.add_argument(
                "--include-edges",
                action="store_true",
                help="Include dependency edges in Markdown",
            )
    dashboard = commands.add_parser(
        "dashboard-view", help="Read Stage 1.5 dashboard JSON"
    )
    _options(dashboard)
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


def _table(rows: list[dict[str, object]], columns: tuple[tuple[str, str], ...]) -> str:
    if not rows:
        return "None."
    lines = [
        "| " + " | ".join(label for _, label in columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
    ]
    lines.extend(
        "| " + " | ".join(_md(row[key]) for key, _ in columns) + " |" for row in rows
    )
    return "\n".join(lines)


def _rows(report: dict[str, object], key: str) -> list[dict[str, object]]:
    rows = report[key]
    assert isinstance(rows, list)
    return rows


def _finding_line(finding: dict[str, object], tier: object) -> str:
    return (
        f"- **{_md(finding['severity'])} · {_md(finding['ruleId'])}** "
        f"(tier {tier}, {_md(finding['threadId'])}) {_md(finding['message'])}"
    )


def _query_markdown(command: str, report: dict[str, object]) -> str:
    lines = [f"# {command.title()}", "", f"Run `{_md(report['runId'])}`"]
    if command == "diagnose":
        lines.extend(
            [
                "",
                f"Task {_md(report['task'])} · {_md(report['runner'])} · {_md(report['model'])}",
            ]
        )
        for item in _rows(report, "threads"):
            lines.extend(["", f"## {_md(item['threadId'])}", "", str(item["status"])])
            if "estimatedTokens" in item:
                lines.append(f"Estimated packet tokens: {item['estimatedTokens']}")
            if "evidencePacket" in item:
                lines.extend(["", "    " + encode(item["evidencePacket"])])
            if "findings" in item:
                lines.extend(
                    _finding_line(finding, report["tier"])
                    for finding in _rows(item, "findings")
                )
        if not report["threads"]:
            lines.extend(["", "No qualifying threads."])
    if command == "findings":
        lines.append("")
        for row in _rows(report, "findings"):
            finding = row["finding"]
            assert isinstance(finding, dict)
            lines.append(_finding_line(finding, row["tier"]))
        if not report["findings"]:
            lines.append("No matching findings.")
    if command == "summary":
        lines.extend(
            [
                "",
                f"{report['threadCount']} threads and {report['findingCount']} findings.",
                "",
                "## Findings",
                "",
                _table(
                    _rows(report, "findingsByRuleAndSeverity"),
                    (("ruleId", "Rule"), ("severity", "Severity"), ("count", "Count")),
                ),
                "",
                "## Outliers",
            ]
        )
    if command in ("summary", "outliers"):
        lines.extend(
            [
                "",
                _table(
                    _rows(report, "outliers"),
                    (
                        ("threadId", "Thread"),
                        ("harness", "Harness"),
                        ("outlierScore", "Score"),
                        ("totalTokens", "Tokens"),
                        ("wasteTokensEst", "Est. waste"),
                        ("loopCount", "Loops"),
                    ),
                ),
            ]
        )
    if command == "summary":
        lines.extend(
            [
                "",
                "## Startup",
                "",
                _table(
                    _rows(report, "startupAudits"),
                    (
                        ("harness", "Harness"),
                        ("instructionChars", "Instruction chars"),
                        ("mcpSchemaTokensEst", "Est. MCP tokens"),
                        ("overBudget", "Over budget"),
                    ),
                ),
            ]
        )
    return "\n".join(lines)


def _query(args: argparse.Namespace, settings: Settings) -> str:
    report: dict[str, object]
    if args.command == "diagnose":
        options = settings.overlay.llm.resolve(
            args.task,
            runner=args.runner,
            model=args.model,
            effort=args.effort,
            max_pruned_chars=args.max_pruned_chars,
        )
        report = diagnose(
            settings,
            options,
            args.task,
            thread_id=args.thread,
            top=args.top,
            dry_run=args.dry_run,
            force=args.force,
        )
    else:
        with queries.read_database(settings.data_dir / "audit.sqlite") as db:
            run = queries.completed_run(db, getattr(args, "run_id", None))
            if args.command == "summary":
                report = queries.summary(db, run)
            elif args.command == "outliers":
                report = {
                    "runId": run.id,
                    "outliers": queries.outliers(
                        db,
                        run.id,
                        limit=args.limit,
                        harness=args.harness,
                        min_score=args.min_score,
                    ),
                }
            else:
                report = {
                    "runId": run.id,
                    "findings": queries.findings(
                        db,
                        run.id,
                        thread_id=args.thread,
                        rule=args.rule,
                        severity=args.severity,
                        tier=args.tier,
                        limit=args.limit,
                    ),
                }
    return (
        encode(report)
        if args.format == "json"
        else _query_markdown(args.command, report)
    )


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
    turning = point["spanId"]
    lines = [
        title,
        (
            f"{_md(episode['causeDomain'])} · {episode['evidenceLevel']} · "
            f"{episode['eventCount']} events · Turning point {_short_markdown(turning, 16)}"
        ),
        "",
    ]
    steps = episode["backwardSlice"]
    references = episode["evidenceRefs"]
    assert isinstance(steps, list) and isinstance(references, list)
    evidence = {item["spanId"] for item in references}
    selected = {i for i, step in enumerate(steps) if step["spanId"] in evidence}
    for i in range(len(steps) - 1, -1, -1):
        if len(selected) >= 4:
            break
        selected.add(i)
    for i in sorted(selected):
        step = steps[i]
        files = step["files"]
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
        label = re.sub(r"(?<!^)(?=[A-Z][a-z])", " ", key)
        if isinstance(value, list):
            lines.extend(["", f"## {label[0].upper()}{label[1:]}", ""])
            if not value:
                lines.append("No observed evidence.")
                continue
            if key == "episodes":
                for episode in value:
                    lines.extend(_episode_markdown(episode))
                continue
            keys = tuple(dict.fromkeys(column for row in value for column in row))
            columns = tuple(
                (column, re.sub(r"(?<!^)(?=[A-Z][a-z])", " ", column))
                for column in keys
            )
            lines.append(
                _table(
                    [
                        {key: _insight_cell(key, row.get(key)) for key in keys}
                        for row in value
                    ],
                    columns,
                )
            )
        elif value is not None:
            lines.extend(["", f"**{label}** {_md(value)}"])
    return "\n".join(lines)


def _insight(args: argparse.Namespace, settings: Settings) -> str:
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
            report = _INSIGHT_METRICS[args.command](db, scope)
    report = {
        "source": scope.source,
        "windowStartMs": scope.start_ms,
        "windowEndMs": scope.end_ms,
        "profile": settings.profile.profile_id,
        **report,
    }
    return (
        encode(report)
        if args.format == "json"
        else _insight_markdown(args.command, report)
    )


def _dashboard_view(args: argparse.Namespace) -> str:
    if args.fixture_stdin:
        return encode(insights_metrics.dashboard_fixture(json.load(sys.stdin)))
    settings = (
        load_settings(args.overlay, args.data_dir, args.profile)
        if args.data_dir is None or args.overlay is None
        else None
    )
    data_dir = settings.data_dir if settings else args.data_dir
    overlay = settings.overlay_dir if settings else args.overlay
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
    with queries.read_database(path) as db:
        try:
            version = db.execute(
                "SELECT value FROM schema_meta WHERE key='schema_version'"
            ).fetchone()
        except sqlite3.Error:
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
                db, scope, sessions, aliases, all_time=all_time
            )
    return encode(value)


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "dashboard-view":
            print(_dashboard_view(args))
            return 0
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
        elif args.command == "run":
            print(_run(args, settings))
        elif args.command in _INSIGHTS:
            print(_insight(args, settings))
        else:
            print(_query(args, settings))
    except (OSError, sqlite3.Error, TypeError, ValueError, SchemaError) as error:
        parser.exit(1, f"workflow-audit: {error}\n")
    return 0
