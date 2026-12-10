import re
from pathlib import Path

from ._extract import (
    INSTRUCTIONS,
    classify_verify_kind,
    command_reads,
    diff_stats_and_hash,
    is_worktree_command,
    normalize_error_hash,
    result_exit_code,
    result_fields,
    text_hash,
    tool_command,
    tool_path,
)
from ._files import private_rel_path
from ._values import Record, array, digest, obj, read_object, string
from ._workspace import repo_key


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
    calls = [obj(value) for value in array(record.get("tool_calls"))]
    tools = [_tool(call) for call in calls]
    if any(tools):
        fields["toolTelemetry"] = tools
    workspace = string(record.get("cwd")) or string(record.get("working_directory"))
    candidates = [workspace, *(_command_workspace(call) for call in calls)]
    if identity := next(
        (key for path in candidates if path and (key := repo_key(path))), None
    ):
        fields["repoKey"] = identity
    return fields


def _command_workspace(call: Record) -> str | None:
    if call.get("name") != "run_command":
        return None
    args = obj(call.get("args"))
    return string(args.get("Cwd")) or string(args.get("cwd"))


def _tool(call: Record) -> Record:
    name, args = string(call.get("name")), obj(call.get("args"))
    path = tool_path(args)
    if path and name in {"read_file", "write_file", "edit_file"}:
        op = {"read_file": "read", "write_file": "write", "edit_file": "edit"}[
            str(name)
        ]
        stats = _stats(op, args)
        return {"files": [[private_rel_path(path), op, list(stats) if stats else None]]}
    command = tool_command(name, args)
    fields: Record = {}
    if kind := classify_verify_kind(name, command):
        fields["verifyKind"] = kind
    if name == "run_command" and isinstance(command, str):
        fields.update(
            {
                "files": [
                    [private_rel_path(path), "read", None]
                    for path in command_reads(command)
                ],
                "worktree": is_worktree_command(command),
            }
        )
    return fields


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
    if not changes:
        return None
    added, deleted, hashes = zip(*changes, strict=True)
    return sum(added), sum(deleted), digest(hashes)
