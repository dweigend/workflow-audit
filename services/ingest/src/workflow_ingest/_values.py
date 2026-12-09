import hashlib
import json
from datetime import UTC, datetime

type Record = dict[str, object]
MAX_COUNT = 2**53 - 1
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
TOKEN_COLUMNS = {
    "inputTokens": "input_tokens",
    "outputTokens": "output_tokens",
    "cacheReadTokens": "cache_read_tokens",
    "cacheWriteTokens": "cache_write_tokens",
    "reasoningTokens": "reasoning_tokens",
}


def obj(value: object) -> Record:
    return value if isinstance(value, dict) else {}


def array(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def strings(value: object) -> list[str]:
    return [item for item in array(value) if isinstance(item, str)]


def string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= MAX_COUNT else None


def iso_ms(value: object) -> int | None:
    if not isinstance(value, str):
        return None
    try:
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=UTC)
        delta = instant - _EPOCH
        return count(
            delta.days * 86_400_000 + delta.seconds * 1000 + delta.microseconds // 1000
        )
    except (ValueError, OverflowError):
        return None


def iso_text(ms: int) -> str:
    instant = datetime.fromtimestamp(ms / 1000, UTC)
    return instant.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def now_ms() -> int:
    return int(datetime.now(UTC).timestamp() * 1000)


def encode(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def digest(value: object) -> str:
    return hashlib.sha256(encode(value).encode()).hexdigest()


def _invalid_constant(name: str) -> object:
    raise ValueError(f"Invalid JSON constant: {name}")


def read_object(raw: bytes | str, *, strict: bool = False) -> Record:
    try:
        return obj(json.loads(raw, parse_constant=_invalid_constant))
    except ValueError:
        if strict:
            raise
        return {}


def usage(record: Record, fields: dict[str, str]) -> Record:
    return {
        canonical: value
        for canonical, native in fields.items()
        if (value := count(record.get(native))) is not None
    }


def populated(record: Record) -> Record:
    return {key: value for key, value in record.items() if value is not None}
