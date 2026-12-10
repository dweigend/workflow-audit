import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

AdapterName = Literal[
    "t3_sqlite",
    "claude_jsonl",
    "codex_jsonl",
    "antigravity_jsonl",
    "git_repos",
    "guard_log",
    "artifact_manifest",
]


class Artifact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: Path
    kind: Literal["instructions", "skill", "mcp_config"]
    name: str | None = None
    harness: str | None = None


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    adapter: AdapterName
    enabled: bool = True
    path: Path | None = None
    mainline: str | None = None
    artifacts: dict[str, Artifact] = Field(default_factory=dict)


def _instruction_basenames(paths: list[str]) -> list[str]:
    return sorted(
        {
            name
            for path in paths
            if (name := Path(path.replace("\\", "/")).name) not in {"", ".", ".."}
        }
    )


class Startup(BaseModel):
    instruction_paths: list[str] = Field(default_factory=list)

    @field_validator("instruction_paths")
    @classmethod
    def instruction_basenames(cls, paths: list[str]) -> list[str]:
        return _instruction_basenames(paths)


class Sidecar(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False


class Config(BaseModel):
    startup: dict[str, Startup] = Field(default_factory=dict)
    on_demand_instruction_paths: dict[str, list[str]] = Field(default_factory=dict)
    data_dir: Path | None = None
    sources: dict[str, Source] = Field(default_factory=dict)
    sidecar: Sidecar = Field(default_factory=Sidecar)

    @field_validator("on_demand_instruction_paths")
    @classmethod
    def on_demand_basenames(
        cls, by_harness: dict[str, list[str]]
    ) -> dict[str, list[str]]:
        return {
            harness: _instruction_basenames(paths)
            for harness, paths in by_harness.items()
        }


def _xdg(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / fallback) / "workflow-audit"


def _resolve(path: Path, base: Path) -> Path:
    return (base / path.expanduser()).resolve()


def load_config(overlay: Path | None, data_dir: Path | None) -> tuple[Path, Config]:
    env_overlay = os.environ.get("WORKFLOW_AUDIT_OVERLAY_DIR")
    directory = overlay or (
        Path(env_overlay) if env_overlay else _xdg("XDG_CONFIG_HOME", ".config")
    )
    directory = directory.expanduser().resolve()
    config_file = directory / "config.toml"
    if not config_file.exists() and (overlay is not None or env_overlay):
        raise FileNotFoundError(config_file)
    config = Config.model_validate(
        tomllib.loads(config_file.read_text()) if config_file.exists() else {}
    )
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
        for artifact in source.artifacts.values():
            artifact.path = _resolve(artifact.path, directory)
        if (
            source.enabled
            and source.adapter != "artifact_manifest"
            and source.path is None
        ):
            raise ValueError(f"{source_id}: path is required")
    return directory, config
