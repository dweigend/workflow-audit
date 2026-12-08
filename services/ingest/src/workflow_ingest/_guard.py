import math

from ._store import Store
from ._values import (
    Record,
    count,
    digest,
    encode,
    iso_ms,
    obj,
    populated,
    read_object,
    string,
)

_FIELDS = {
    "scope": "scope",
    "kind": "kind",
    "what": "what",
    "provider": "provider",
}
_COUNTS = {
    "turns": "turns",
    "ctx": "contextTokens",
    "ctx_max": "contextMaxTokens",
}


def _metric(value: object) -> int | float | None:
    if isinstance(value, float) and math.isfinite(value) and value >= 0:
        return value
    return count(value)


def collect(store: Store, record: Record, state: Record, key: str, index: int) -> None:
    at = count(record.get("at"))
    mode = record.get("mode")
    alert = obj(record.get("alert"))
    level = alert.get("level")
    scope = string(alert.get("scope"))
    if (
        at is None
        or not store.includes(at)
        or scope is None
        or level not in ("warn", "stop")
    ):
        return
    thread = string(alert.get("thread"))
    kind = string(alert.get("kind")) or string(alert.get("what"))
    payload = populated(
        {
            "occurredAtMs": at,
            "mode": mode,
            "level": level,
            "threadId": thread,
            **{wire: string(alert.get(native)) for native, wire in _FIELDS.items()},
            **{wire: count(alert.get(native)) for native, wire in _COUNTS.items()},
            "burn": _metric(alert.get("burn")),
            "value": _metric(alert.get("value")),
            "lastAtMs": iso_ms(alert.get("last")),
            "running": alert.get("running")
            if type(alert.get("running")) is bool
            else None,
            "isOrchestrator": alert.get("is_orchestrator")
            if type(alert.get("is_orchestrator")) is bool
            else None,
        }
    )
    store.db.execute(
        "INSERT OR IGNORE INTO guard_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            digest([store.source_id, key, index, payload]),
            at,
            mode,
            level,
            scope,
            thread,
            kind,
            encode(payload),
        ),
    )


def parse(raw: bytes) -> Record:
    fields = raw.split(maxsplit=2)
    if len(fields) != 3 or fields[1] not in (b"ACT", b"DRY"):
        return {}
    return {
        "at": iso_ms(fields[0].decode("ascii", errors="replace")),
        "mode": fields[1].decode("ascii"),
        "alert": read_object(fields[2]),
    }
