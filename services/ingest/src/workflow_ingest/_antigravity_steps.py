from pathlib import Path

from ._extract import (
    command_reads,
    command_text,
    diff_stats_and_hash,
    is_verify_command,
    is_worktree_command,
    normalize_error_hash,
    result_exit_code,
    result_fields,
    tool_path,
)
from ._files import private_rel_path
from ._values import (
    Record,
    array,
    count,
    digest,
    iso_ms,
    obj,
    populated,
    read_object,
    string,
    usage,
)
from ._workspace import repo_key

_TOKENS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cacheReadTokens": "cache_read_tokens",
}


def snapshot_record(record: Record, system: Path | None) -> tuple[Record, str | None]:
    at = iso_ms(record.get("created_at"))
    if at is None:
        return {}, None
    step = count(record.get("step_index"))
    kind, status = string(record.get("type")), string(record.get("status"))
    calls = [obj(value) for value in array(record.get("tool_calls"))]
    fields = populated(
        {
            "step": step,
            "at": at,
            "type": kind,
            "status": status,
            "origin": string(record.get("source")),
            "model": string(record.get("model")),
            "tokens": usage(record, _TOKENS),
            "tools": [string(call.get("name")) for call in calls],
            "error": record.get("error") is not None,
            "errorCode": count(record.get("error_code")),
            "exitCode": count(record.get("exit_code")),
        }
    )
    content = record.get("content")
    body = content if isinstance(content, str) else None
    if kind == "GENERIC" and system is not None and step is not None:
        try:
            body = (
                (system / "steps" / str(step) / "output.txt")
                .read_bytes()
                .decode("utf-8", errors="replace")
            )
        except FileNotFoundError:
            pass
    if kind == "GENERIC" or status == "ERROR":
        fields["result"] = dict(result_fields(body))
    if status == "ERROR":
        error = string(record.get("error")) or body
        code = result_exit_code(error, record.get("exit_code"))
        fields.update(errorHash=normalize_error_hash(error, code), exitCode=code)
    tools = [_tool(call) for call in calls]
    if any(tools):
        fields["toolTelemetry"] = tools
    workspace = string(record.get("cwd")) or string(record.get("working_directory"))
    for path in [workspace, *(_command_workspace(call) for call in calls)]:
        if path and (identity := repo_key(path)):
            fields["repoKey"] = identity
            break
    return fields, body


def _command_workspace(call: Record) -> str | None:
    args = obj(call.get("args")) if call.get("name") == "run_command" else {}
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
    if name == "run_command" and (command := command_text(args)) is not None:
        return {
            "files": [
                [private_rel_path(path), "read", None]
                for path in command_reads(command)
            ],
            "worktree": is_worktree_command(command),
            "verify": is_verify_command(command),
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
    if not changes:
        return None
    added, deleted, hashes = zip(*changes, strict=True)
    return sum(added), sum(deleted), digest(hashes)
