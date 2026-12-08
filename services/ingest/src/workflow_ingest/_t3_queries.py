from dataclasses import dataclass

PREFIX = "orchestration_v2_projection_"


@dataclass(frozen=True)
class Projection:
    name: str
    id: str
    clock: str
    fields: str


def text(path: str) -> str:
    return f"CASE WHEN json_valid(p.payload_json) AND json_type(p.payload_json, '$.{path}') = 'text' THEN json_extract(p.payload_json, '$.{path}') END"


def integer(path: str) -> str:
    return f"CASE WHEN json_valid(p.payload_json) AND json_type(p.payload_json, '$.{path}') = 'integer' THEN json_extract(p.payload_json, '$.{path}') END"


THREADS = Projection(
    "threads",
    "thread_id",
    "p.updated_at",
    "p.thread_id, p.title, p.default_provider AS harness, p.created_at, p.archived_at, p.deleted_at, "
    f"p.project_id, ({text('worktreePath')} IS NOT NULL) AS worktree",
)

RUNS = Projection(
    "runs",
    "run_id",
    "max(p.requested_at, coalesce(p.completed_at, p.requested_at))",
    "p.thread_id, p.provider AS harness, p.requested_at, p.completed_at, "
    f"{text('modelSelection.model')} AS requested_model, p.payload_json",
)

TURN_ITEMS = Projection(
    "turn_items",
    "turn_item_id",
    "p.updated_at",
    "p.thread_id, p.parent_item_id, p.provider_turn_id, p.type, p.status, "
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

PROVIDER_TURNS = Projection(
    "provider_turns",
    "provider_turn_id",
    "max(coalesce(p.started_at, p.completed_at), coalesce(p.completed_at, p.started_at))",
    "p.thread_id, p.started_at, p.completed_at, p.provider_thread_id, p.run_attempt_id, "
    f"{text('model')} AS executed_model, {integer('tokenUsage.usedTokens')} AS context_total_tokens, "
    f"{text('turnTokenUsage.usageStatus')} AS usage_status, "
    + ", ".join(
        f"{integer(f'turnTokenUsage.{path}')} AS {column}"
        for column, path in _USAGE_FIELDS.items()
    )
    + ", "
    + ", ".join(
        f"{integer(f'tokenUsage.{path}')} AS context_{column}"
        for column, path in {
            "input_tokens": "inputTokens",
            "output_tokens": "outputTokens",
            "cache_read_tokens": "cachedInputTokens",
            "reasoning_tokens": "reasoningOutputTokens",
        }.items()
    ),
)

SUBAGENTS = Projection(
    "subagents",
    "subagent_id",
    "p.updated_at",
    "p.thread_id, p.child_thread_id, p.origin, p.status, p.started_at, p.completed_at, "
    f"{text('role')} AS role",
)

TRANSFERS = Projection(
    "context_transfers",
    "context_transfer_id",
    "p.updated_at",
    "p.source_thread_id, p.target_thread_id, p.type AS strategy, p.status, "
    "p.source_provider, p.target_provider, "
    f"{integer('contextBeforeTokens')} AS context_before_tokens, "
    f"{integer('contextAfterTokens')} AS context_after_tokens",
)

HANDOFFS = Projection(
    "context_handoffs",
    "context_handoff_id",
    "p.updated_at",
    "p.thread_id AS source_thread_id, p.to_provider_thread_id, p.strategy, p.status, "
    f"{integer('contextBeforeTokens')} AS context_before_tokens, "
    f"{integer('contextAfterTokens')} AS context_after_tokens",
)

PROVIDER_THREADS = Projection(
    "provider_threads",
    "provider_thread_id",
    "p.updated_at",
    "p.thread_id, p.provider AS harness, "
    f"{text('nativeThreadRef.nativeId')} AS native_session_id",
)

CHECKPOINTS = Projection(
    "checkpoints",
    "checkpoint_id",
    "p.captured_at",
    "p.thread_id, p.run_id, p.payload_json",
)
