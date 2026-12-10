from dataclasses import dataclass

PREFIX = "orchestration_v2_projection_"


@dataclass(frozen=True)
class Projection:
    name: str
    fields: str
    clock: str = "p.updated_at"

    @property
    def id(self) -> str:
        return (
            "attempt_id"
            if self.name == "run_attempts"
            else f"{self.name.removesuffix('s')}_id"
        )


def _json(path: str, kind: str, alias: str) -> str:
    payload = f"{alias}.payload_json"
    return f"CASE WHEN json_valid({payload}) AND json_type({payload}, '$.{path}') = '{kind}' THEN json_extract({payload}, '$.{path}') END"


def text(path: str, alias: str = "p") -> str:
    return _json(path, "text", alias)


def integer(path: str) -> str:
    return _json(path, "integer", "p")


THREADS = Projection(
    "threads",
    "p.thread_id, p.title, p.default_provider AS harness, p.created_at, p.archived_at, p.deleted_at, "
    f"p.project_id, ({text('worktreePath')} IS NOT NULL) AS worktree",
)

RUNS = Projection(
    "runs",
    "p.thread_id, p.provider AS harness, p.requested_at, p.completed_at, "
    f"{text('modelSelection.model')} AS requested_model, p.payload_json",
    clock="max(p.requested_at, coalesce(p.completed_at, p.requested_at))",
)

TURN_ITEMS = Projection(
    "turn_items",
    "p.thread_id, p.parent_item_id, p.type, p.status, "
    f"{text('startedAt')} AS started_at, {text('completedAt')} AS completed_at, "
    f"{text('toolName')} AS tool_name, p.payload_json",
)

_USAGE_FIELDS = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_read_tokens": "cachedInputTokens",
    "cache_write_tokens": "cacheCreationTokens",
    "reasoning_tokens": "reasoningTokens",
}
_CONTEXT_FIELDS = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_read_tokens": "cachedInputTokens",
    "reasoning_tokens": "reasoningOutputTokens",
}

PROVIDER_TURNS = Projection(
    "provider_turns",
    "p.thread_id, p.started_at, p.completed_at, "
    f"{text('model')} AS executed_model, {integer('tokenUsage.usedTokens')} AS context_total_tokens, "
    f"{text('turnTokenUsage.usageStatus')} AS usage_status, "
    + ", ".join(
        f"{integer(f'turnTokenUsage.{path}')} AS {column}"
        for column, path in _USAGE_FIELDS.items()
    )
    + ", "
    + ", ".join(
        f"{integer(f'tokenUsage.{path}')} AS context_{column}"
        for column, path in _CONTEXT_FIELDS.items()
    ),
    clock="max(coalesce(p.started_at, p.completed_at), coalesce(p.completed_at, p.started_at))",
)

SUBAGENTS = Projection(
    "subagents",
    "p.thread_id, p.child_thread_id, p.origin, p.status, p.started_at, p.completed_at, "
    f"{text('role')} AS role",
)

_CONTEXT_COUNTS = (
    f"{integer('contextBeforeTokens')} AS context_before_tokens, "
    f"{integer('contextAfterTokens')} AS context_after_tokens"
)

TRANSFERS = Projection(
    "context_transfers",
    "p.source_thread_id, p.target_thread_id, p.type AS strategy, p.status, "
    f"p.source_provider, p.target_provider, {_CONTEXT_COUNTS}",
)

HANDOFFS = Projection(
    "context_handoffs",
    "p.thread_id AS source_thread_id, p.strategy, p.status, " + _CONTEXT_COUNTS,
)

PROVIDER_THREADS = Projection(
    "provider_threads",
    "p.thread_id, p.provider AS harness, "
    f"{text('nativeThreadRef.nativeId')} AS native_session_id",
)

CHECKPOINTS = Projection(
    "checkpoints",
    "p.thread_id, p.run_id, p.payload_json",
    clock="p.captured_at",
)

RUN_ATTEMPTS = Projection("run_attempts", "")
