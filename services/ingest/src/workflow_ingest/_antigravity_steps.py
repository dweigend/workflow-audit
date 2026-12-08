import re
from pathlib import Path

from ._extract import (
    INSTRUCTIONS,
    command_reads,
    diff_stats_and_hash,
    is_worktree_command,
    normalize_error_hash,
    normalize_rel_path,
    result_exit_code,
    result_fields,
    text_hash,
    tool_path,
)
from ._values import Record, array, digest, obj, read_object, string


def step_telemetry(
    record: Record, sidecar: Path | None, expected: tuple[str, ...]
) -> Record:
    kind = record.get("type")
    content = record.get("content")
    body = content if isinstance(content, str) else None
    fields: Record = {}
    if kind == "SYSTEM_MESSAGE" and body is not None:
        candidates = set(expected) | INSTRUCTIONS
        fields["delivered"] = sorted(
            name
            for name in candidates
            if re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w.-])", body)
        )
        fields["system"] = text_hash(body)
    if kind == "GENERIC" or record.get("status") == "ERROR":
        representation = (
            "truncated"
            if "content" in array(record.get("truncated_fields"))
            else "transcript"
        )
        if sidecar is not None and kind == "GENERIC":
            try:
                body = sidecar.read_bytes().decode("utf-8", errors="replace")
            except FileNotFoundError:
                pass
            else:
                representation = "sidecar"
        fields["result"] = dict(result_fields(body, representation))
    if record.get("status") == "ERROR":
        error = string(record.get("error")) or body
        code = result_exit_code(error, record.get("exit_code"))
        fields.update(errorHash=normalize_error_hash(error, code), exitCode=code)
    tools = [_tool(obj(value)) for value in array(record.get("tool_calls"))]
    if any(tool for tool in tools):
        fields["toolTelemetry"] = tools
    return fields


def _tool(call: Record) -> Record:
    name, args = call.get("name"), obj(call.get("args"))
    path = tool_path(args)
    if path and name in {"read_file", "write_file", "edit_file"}:
        op = {"read_file": "read", "write_file": "write", "edit_file": "edit"}[
            str(name)
        ]
        stats = _stats(op, args)
        return {
            "files": [[normalize_rel_path(path), op, list(stats) if stats else None]]
        }
    if name == "run_command" and (command := string(args.get("CommandLine"))):
        return {
            "files": [
                [normalize_rel_path(path), "read", None]
                for path in command_reads(command)
            ],
            "worktree": is_worktree_command(command),
        }
    return {}


def _stats(op: str, args: Record) -> tuple[int, int, str] | None:
    if op == "write" and isinstance(args.get("Content"), str):
        return diff_stats_and_hash(("", str(args["Content"])))
    if op != "edit":
        return None
    edits = args.get("Edits", [args])
    if isinstance(edits, str):
        edits = read_object('{"edits":' + edits + "}").get("edits")
    changes = [
        diff_stats_and_hash((str(edit["Target"]), str(edit["Replacement"])))
        for value in array(edits)
        if isinstance((edit := obj(value)).get("Target"), str)
        and isinstance(edit.get("Replacement"), str)
    ]
    if changes:
        return (
            sum(entry[0] for entry in changes),
            sum(entry[1] for entry in changes),
            digest([entry[2] for entry in changes]),
        )
    return None
