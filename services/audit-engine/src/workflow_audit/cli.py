import argparse
import re
import sqlite3
import time
from math import isfinite
from pathlib import Path

from jsonschema.exceptions import ValidationError as SchemaError
from workflow_audit_contracts import OrchestrationTree

from . import queries
from .analysis import analyze
from .config import DEFAULT_TOP, RUNNERS, TASKS, Settings, load_settings
from .diagnosis import diagnose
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
        elif args.command == "run":
            print(_run(args, settings))
        else:
            print(_query(args, settings))
    except (OSError, sqlite3.Error, TypeError, ValueError, SchemaError) as error:
        parser.exit(1, f"workflow-audit: {error}\n")
    return 0
