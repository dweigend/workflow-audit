"""Record extracted adapter telemetry."""

from __future__ import annotations

from dataclasses import dataclass

from ._extract import (
    ResultFields,
    command_reads,
    diff_stats_and_hash,
    is_worktree_command,
    normalize_error_hash,
    result_fields,
    skill_path_name,
)
from ._store import Span, Store


@dataclass(frozen=True)
class TranscriptEvent:
    store: Store
    thread_id: str
    harness: str
    at: int
    locator: str

    def span(self, span_id: str, kind: str) -> Span:
        return Span(span_id, self.thread_id, self.harness, kind, self.at, self.locator)

    def files(self, span_id: str, root: str | None) -> ToolFiles:
        return ToolFiles(self.store, span_id, self.thread_id, root)


@dataclass(frozen=True)
class ToolCompletion:
    body: str | None
    exit_code: int | None
    failed: bool
    detail: str | None = None
    error_type: str | None = None
    representation: str = "transcript"

    @property
    def error_hash(self) -> str | None:
        if self.failed:
            return normalize_error_hash(self.detail, self.exit_code, self.error_type)
        return None

    @property
    def fields(self) -> ResultFields:
        return result_fields(self.body, self.representation)

    def finish(self, store: Store, span_id: str, at: int) -> None:
        store.finish_tool(
            span_id, at, self.error_hash, exit_code=self.exit_code, **self.fields
        )


type FileStats = tuple[int | None, int | None, str | None]


@dataclass(frozen=True)
class ToolFiles:
    store: Store
    span_id: str
    thread_id: str
    root: str | None

    def record(self, path: str, op: str, stats: FileStats | None = None) -> None:
        # The store owns path redaction and the stable file operation ID.
        self.store.file_op(self.span_id, self.thread_id, path, op, self.root, stats)

    def patch(self, path: str, op: str, patch: str | tuple[str, str] | None) -> None:
        self.record(path, op, diff_stats_and_hash(patch) if patch else None)

    def command(self, command: str, harness: str, at: int | None) -> None:
        self.store.clear_file_ops(self.span_id, "read")
        for path in command_reads(command):
            self.record(path, "read")
        if at is not None and is_worktree_command(command):
            self.store.thread(
                self.thread_id, harness, at, at, worktree_trigger="git_worktree_add"
            )

    def read(self, path: str, harness: str, *, loaded: bool) -> None:
        self.record(path, "read")
        if loaded and (skill := skill_path_name(path)) is not None:
            self.store.provenance(self.thread_id, harness, loaded=[skill])
