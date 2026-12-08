import os
import tomllib
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from workflow_audit_contracts import PolicyProfile, ProfileRef, VerdictRegime

type Positive = Annotated[int, Field(gt=0)]
type Ratio = Annotated[float, Field(gt=0, le=1)]
type Task = Literal["triage", "rubric", "deep_diagnosis"]
type Runner = Literal["acp_stdio", "claude_cli", "codex_cli", "agy_cli"]
type Text = Annotated[str, Field(min_length=1)]
type TimeoutSeconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]

TASKS: tuple[Task, ...] = ("triage", "rubric", "deep_diagnosis")
RUNNERS: tuple[Runner, ...] = ("acp_stdio", "claude_cli", "codex_cli", "agy_cli")
DEFAULT_TOP = 3


class SettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Rules(SettingsModel):
    cache_ratio_drop: Ratio = 0.30
    context_spike_tokens: Positive = 8_000
    tool_cycle_max_width: Annotated[int, Field(ge=2, le=16)] = 4
    oversized_tool_output_tokens: Positive = 8_000
    delegation_fan_out: Positive = 4
    child_context_tokens: Positive = 100_000
    orchestrator_context_tokens: Positive = 150_000
    orchestrator_turns: Positive = 40
    worktrees_per_project: Positive = 3
    handoff_min_reduction: Ratio = 0.10
    outlier_fraction: Ratio = 0.20


class StartupSource(SettingsModel):
    instruction_paths: list[str] = Field(default_factory=list)
    skill_paths: list[str] = Field(default_factory=list)
    mcp_paths: list[str] = Field(default_factory=list)
    budget_chars: Positive | None = None


class RunnerOptions(SettingsModel):
    runner: Runner = "codex_cli"
    model: Text | None = None
    effort: Text | None = Field(
        default=None, validation_alias=AliasChoices("effort", "reasoning_effort")
    )
    command: Text | None = None
    args: list[str] = Field(default_factory=list)
    timeout_seconds: TimeoutSeconds = 120.0
    max_pruned_chars: Positive = 14_000


class LLMSettings(RunnerOptions):
    max_top: Positive = DEFAULT_TOP
    tasks: dict[Task, RunnerOptions] = Field(default_factory=dict)

    def resolve(self, task: Task, **overrides: object) -> RunnerOptions:
        base = self.model_dump(exclude={"tasks", "max_top"})
        task_options = self.tasks.get(task)
        if task_options is not None:
            base.update(task_options.model_dump(exclude_unset=True))
        base.update(
            {key: value for key, value in overrides.items() if value is not None}
        )
        return RunnerOptions.model_validate(base)


class Overlay(SettingsModel):
    # Shared config also contains sections owned by the other services.
    model_config = ConfigDict(extra="ignore", strict=True)

    data_dir: str | None = None
    profile: str = "default"
    profile_version: Positive | None = None
    window: str = "7d"
    rules: Rules = Field(default_factory=Rules)
    startup: dict[str, StartupSource] = Field(default_factory=dict)
    llm: LLMSettings = Field(default_factory=LLMSettings)


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    overlay_dir: Path
    overlay: Overlay
    profile: PolicyProfile
    profiles: dict[tuple[str, int], PolicyProfile]


def profile_ref(profile: PolicyProfile) -> ProfileRef:
    return ProfileRef.model_validate(
        {"profileId": profile.profile_id, "profileVersion": profile.profile_version}
    )


def _xdg(variable: str, fallback: str) -> Path:
    return Path(os.environ.get(variable) or Path.home() / fallback) / "workflow-audit"


def _profiles(overlay_dir: Path) -> dict[tuple[str, int], PolicyProfile]:
    default = files("workflow_audit").joinpath("default.toml")
    if not default.is_file():
        default = Path(__file__).resolve().parents[2] / "profiles" / "default.toml"
    profiles = {}
    seen_overlay = set()
    for path in [default, *sorted((overlay_dir / "profiles").glob("*.toml"))]:
        profile = PolicyProfile.from_wire(
            tomllib.loads(path.read_text(encoding="utf-8"))
        )
        regime = profile.review_regime
        if isinstance(regime, VerdictRegime) and (
            not regime.verdict_order
            or len(set(regime.verdict_order)) != len(regime.verdict_order)
        ):
            raise ValueError(f"{path.name}: verdictOrder must contain unique verdicts")
        key = (profile.profile_id, profile.profile_version)
        if path != default:
            if key in seen_overlay:
                raise ValueError(f"Duplicate overlay profile {key[0]} version {key[1]}")
            seen_overlay.add(key)
        profiles[key] = profile
    return profiles


def load_settings(
    overlay_dir: Path | None, data_dir: Path | None, profile_id: str | None
) -> Settings:
    overlay_env = os.environ.get("WORKFLOW_AUDIT_OVERLAY_DIR")
    data_env = os.environ.get("WORKFLOW_AUDIT_DATA_DIR")
    overlay_dir = overlay_dir or (
        Path(overlay_env) if overlay_env else _xdg("XDG_CONFIG_HOME", ".config")
    )
    config_path = overlay_dir.expanduser() / "config.toml"
    overlay = Overlay.model_validate(
        tomllib.loads(config_path.read_text(encoding="utf-8"))
        if config_path.exists()
        else {}
    )
    configured_data = (
        config_path.parent / Path(overlay.data_dir).expanduser()
        if overlay.data_dir
        else None
    )
    data_dir = (
        data_dir
        or (Path(data_env) if data_env else None)
        or configured_data
        or _xdg("XDG_DATA_HOME", ".local/share")
    )
    profiles = _profiles(config_path.parent)
    selected_id = profile_id or overlay.profile
    version = overlay.profile_version if profile_id in (None, overlay.profile) else None
    candidates = [
        profile
        for (key, rev), profile in profiles.items()
        if key == selected_id and (version is None or rev == version)
    ]
    if not candidates:
        raise ValueError(
            f"Unknown policy profile {selected_id!r} (version {version or 'latest'})"
        )
    return Settings(
        data_dir.expanduser(),
        config_path.parent,
        overlay,
        max(candidates, key=lambda profile: profile.profile_version),
        profiles,
    )
