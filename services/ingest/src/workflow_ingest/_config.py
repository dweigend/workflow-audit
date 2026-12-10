import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AdapterName = Literal[
    "t3_sqlite",
    "claude_jsonl",
    "codex_jsonl",
    "antigravity_jsonl",
    "git_repos",
]


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adapter: AdapterName
    enabled: bool = True
    path: Path | None = None
    mainline: str | None = None


class Config(BaseModel):
    data_dir: Path | None = None
    sources: dict[str, Source] = Field(default_factory=dict)


def _xdg(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / fallback) / "workflow-audit"


def _resolve(path: Path, base: Path) -> Path:
    return (base / path.expanduser()).resolve()


def load_config(overlay: Path | None, data_dir: Path | None) -> Config:
    env_overlay = os.environ.get("WORKFLOW_AUDIT_OVERLAY_DIR")
    directory = overlay or (
        Path(env_overlay) if env_overlay else _xdg("XDG_CONFIG_HOME", ".config")
    )
    directory = directory.expanduser().resolve()
    config_file = directory / "config.toml"
    if not config_file.exists() and (overlay is not None or env_overlay):
        raise FileNotFoundError(config_file)
    raw = tomllib.loads(config_file.read_text()) if config_file.exists() else {}
    sources = raw.get("sources")
    if isinstance(sources, dict):
        raw["sources"] = {
            name: entry
            for name, entry in sources.items()
            if not isinstance(entry, dict)
            or entry.get("adapter") not in ("artifact_manifest", "guard_log")
        }
    config = Config.model_validate(raw)
    if config.data_dir is not None:
        config.data_dir = _resolve(config.data_dir, directory)
    env_data = os.environ.get("WORKFLOW_AUDIT_DATA_DIR")
    config.data_dir = (
        (
            data_dir
            or (Path(env_data) if env_data else None)
            or config.data_dir
            or _xdg("XDG_DATA_HOME", ".local/share")
        )
        .expanduser()
        .resolve()
    )
    for source_id, source in config.sources.items():
        if not source_id.strip():
            raise ValueError("Source names must be nonempty")
        if source.path is not None:
            source.path = _resolve(source.path, directory)
        if source.enabled and source.path is None:
            raise ValueError(f"{source_id}: path is required")
    return config
