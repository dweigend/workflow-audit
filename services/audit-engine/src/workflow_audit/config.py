import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

type Positive = Annotated[int, Field(gt=0)]


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StartupSource(SettingsModel):
    instruction_paths: list[str] = Field(default_factory=list)
    skill_paths: list[str] = Field(default_factory=list)
    mcp_paths: list[str] = Field(default_factory=list)
    budget_chars: Positive | None = None


class Overlay(SettingsModel):
    # Shared config also contains sections owned by the other services.
    model_config = ConfigDict(extra="ignore", strict=True)

    data_dir: str | None = None
    worktree_zombie_hours: Positive = 24
    startup: dict[str, StartupSource] = Field(default_factory=dict)


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    overlay_dir: Path
    overlay: Overlay


def _xdg(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / fallback) / "workflow-audit"


def _env_path(variable: str) -> Path | None:
    value = os.environ.get(variable)
    return Path(value) if value else None


def load_settings(overlay_dir: Path | None, data_dir: Path | None) -> Settings:
    root = (
        overlay_dir
        or _env_path("WORKFLOW_AUDIT_OVERLAY_DIR")
        or _xdg("XDG_CONFIG_HOME", ".config")
    ).expanduser()
    path = root / "config.toml"
    raw = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    overlay = Overlay.model_validate(raw)
    configured = (
        root / Path(overlay.data_dir).expanduser() if overlay.data_dir else None
    )
    data_dir = (
        data_dir
        or _env_path("WORKFLOW_AUDIT_DATA_DIR")
        or configured
        or _xdg("XDG_DATA_HOME", ".local/share")
    )

    return Settings(data_dir.expanduser(), root, overlay)
