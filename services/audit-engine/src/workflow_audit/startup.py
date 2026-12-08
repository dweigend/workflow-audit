import json
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .config import Settings, StartupSource


@dataclass(frozen=True)
class StartupAudit:
    harness: str
    instruction_chars: int
    skill_frontmatter_chars: int
    mcp_tool_count: int
    mcp_schema_tokens_est: int
    budget_chars: int | None
    over_budget: bool
    detail: dict[str, object]

    def to_wire(self) -> dict[str, object]:
        return {
            "harness": self.harness,
            "instructionChars": self.instruction_chars,
            "skillFrontmatterChars": self.skill_frontmatter_chars,
            "mcpToolCount": self.mcp_tool_count,
            "mcpSchemaTokensEst": self.mcp_schema_tokens_est,
            "budgetChars": self.budget_chars,
            "overBudget": self.over_budget,
            "detail": self.detail,
        }


class McpTool(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    name: str
    description: str | None = None
    input_schema: dict[str, object] = Field(alias="inputSchema")
    output_schema: dict[str, object] | None = Field(default=None, alias="outputSchema")


@dataclass(frozen=True)
class McpServer:
    tools: list[McpTool] | None
    enabled: bool = True
    has_next_page: bool = False


def _skill_files(root: Path, visited: set[tuple[int, int]]) -> Iterator[Path]:
    pending = [root]
    while pending:
        directory = pending.pop()
        stat = directory.stat()
        identity = (stat.st_dev, stat.st_ino)
        if identity in visited:
            continue
        visited.add(identity)
        for child in sorted(directory.iterdir(), reverse=True):
            if child.is_dir():
                pending.append(child)
            elif child.name == "SKILL.md" and child.is_file():
                yield child


def _paths(root: Path, values: list[str], *, skills: bool = False) -> list[Path]:
    result: dict[Path, Path] = {}
    visited: set[tuple[int, int]] = set()
    for value in values:
        path = root / Path(value).expanduser()
        candidates = _skill_files(path, visited) if skills and path.is_dir() else [path]
        for candidate in candidates:
            result.setdefault(candidate.resolve(), candidate)
    return list(result.values())


def _frontmatter_chars(text: str) -> int:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return 0
    return next(
        (
            sum(map(len, lines[1:index]))
            for index, line in enumerate(lines[1:], 1)
            if line.strip() in {"---", "..."}
        ),
        0,
    )


def _tools(value: object, path: Path) -> list[McpTool]:
    if not isinstance(value, list):
        raise TypeError(f"{path.name}: MCP tools must be an array")
    return [McpTool.model_validate(item) for item in value]


def _server(raw: object, path: Path) -> McpServer:
    if not isinstance(raw, dict):
        raise TypeError(f"{path.name}: MCP server settings must be an object")
    return McpServer(
        _tools(raw["tools"], path) if "tools" in raw else None,
        raw.get("enabled") is not False and raw.get("disabled") is not True,
        bool(raw.get("nextCursor")),
    )


def _mcp_file(path: Path) -> dict[str, McpServer]:
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return {}
    content = tomllib.loads(raw) if path.suffix == ".toml" else json.loads(raw)
    if isinstance(content, list):
        return {path.stem: McpServer(_tools(content, path))}
    if not isinstance(content, dict):
        raise TypeError(f"{path.name}: MCP inventory must be an object or tools array")
    registry = content.get("mcpServers", content.get("mcp_servers"))
    if registry is not None:
        if not isinstance(registry, dict):
            raise ValueError(f"{path.name}: MCP server registry must be an object")
        return {name: _server(entry, path) for name, entry in registry.items()}
    listing = content.get("result", content)
    if isinstance(listing, dict) and "tools" in listing:
        name = content.get("server", path.stem)
        if not isinstance(name, str) or not name:
            raise ValueError(f"{path.name}: MCP server name must be a non-empty string")
        return {name: _server(listing, path)}
    return {}


def _tokens(chars: int) -> int:
    return (chars + 3) // 4


def _mcp_metrics(paths: list[Path]) -> tuple[int, int, list[dict[str, object]], bool]:
    servers: dict[str, McpServer] = {}
    for path in paths:
        for name, server in _mcp_file(path).items():
            prior = servers.get(name)
            if prior is None:
                servers[name] = server
                continue
            tools = prior.tools
            if server.tools is not None:
                tools = [*(prior.tools or []), *server.tools]
            servers[name] = McpServer(
                tools,
                prior.enabled and server.enabled,
                prior.has_next_page or server.has_next_page,
            )
    detail: list[dict[str, object]] = []
    count = tokens = 0
    for name, server in sorted(servers.items()):
        if not server.enabled:
            continue
        tools = {tool.name: tool for tool in server.tools or []}
        estimate = sum(
            _tokens(
                len(
                    json.dumps(
                        tool.model_dump(by_alias=True, exclude_none=True),
                        ensure_ascii=False,
                        separators=(",", ":"),
                        sort_keys=True,
                    )
                )
            )
            for tool in tools.values()
        )
        count += len(tools)
        tokens += estimate
        detail.append(
            {
                "server": name,
                "toolCount": len(tools) if server.tools is not None else None,
                "schemaTokensEst": estimate if server.tools is not None else None,
            }
        )
    complete = not any(
        server.has_next_page or (server.enabled and server.tools is None)
        for server in servers.values()
    )
    return count, tokens, detail, complete


def _measure(harness: str, source: StartupSource, settings: Settings) -> StartupAudit:
    root = settings.overlay_dir
    instructions = _paths(root, source.instruction_paths)
    skills = _paths(root, source.skill_paths, skills=True)
    instruction_chars = sum(
        len(path.read_text(encoding="utf-8")) for path in instructions
    )
    frontmatter_chars = sum(
        _frontmatter_chars(path.read_text(encoding="utf-8")) for path in skills
    )
    tools, schema_tokens, servers, complete = _mcp_metrics(
        _paths(root, source.mcp_paths)
    )
    startup_tokens = _tokens(instruction_chars + frontmatter_chars) + schema_tokens
    budget = next(
        (
            budget
            for budget in settings.profile.harness_budgets
            if budget.harness == harness
        ),
        None,
    )
    limits = {
        "startupChars": source.budget_chars,
        "startupTokens": budget.max_startup_tokens if budget else None,
        "toolSchemaTokens": budget.max_tool_schema_tokens if budget else None,
    }
    observed = {
        "startupChars": instruction_chars + frontmatter_chars,
        "startupTokens": startup_tokens,
        "toolSchemaTokens": schema_tokens,
    }
    exceeded = [
        name
        for name, limit in limits.items()
        if limit is not None and observed[name] > limit
    ]
    return StartupAudit(
        harness,
        instruction_chars,
        frontmatter_chars,
        tools,
        schema_tokens,
        source.budget_chars,
        bool(exceeded),
        {
            "instructionFileCount": len(instructions),
            "skillFileCount": len(skills),
            "startupTokensEst": startup_tokens,
            "limits": limits,
            "exceeded": exceeded,
            "mcpServers": servers,
            "mcpInventoryComplete": complete,
        },
    )


def measure_startup(settings: Settings) -> list[StartupAudit]:
    return [
        _measure(harness, source, settings)
        for harness, source in sorted(settings.overlay.startup.items())
    ]
