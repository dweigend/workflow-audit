import asyncio
import json
from typing import Any

from .config import RunnerOptions
from .store import encode

MAX_OUTPUT_BYTES = 256 * 1024


class ProtocolError(ValueError):
    pass


def _select(value: object, key: str, **criteria: str) -> dict[str, Any]:
    if not isinstance(value, list):
        return {}
    for option in value:
        if not isinstance(option, dict) or not isinstance(option.get(key), str):
            continue
        if all(option.get(name) == expected for name, expected in criteria.items()):
            return option
    return {}


class ACP:
    """One ACP v1 session over newline-delimited JSON-RPC."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdin is not None and process.stdout is not None
        self.stdin = process.stdin
        self.stdout = process.stdout
        self.request_id = 0
        self.session_id: str | None = None
        self.chunks: list[str] = []
        self.chunk_bytes = 0
        self.message_id: str | None = None

    async def send(self, message: dict[str, object]) -> None:
        self.stdin.write((encode({"jsonrpc": "2.0", **message}) + "\n").encode())
        await self.stdin.drain()

    async def request(self, method: str, params: dict[str, object]) -> dict[str, Any]:
        self.request_id += 1
        await self.send({"id": self.request_id, "method": method, "params": params})
        while True:
            try:
                line = await self.stdout.readline()
                message = json.loads(line) if line else None
            except ValueError as error:
                raise ValueError(
                    f"ACP returned invalid or oversized JSON during {method}"
                ) from error
            if line == b"":
                raise ValueError(
                    f"ACP closed stdout during {method}. Check the command and its sign-in."
                )
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise ValueError(
                    f"ACP returned an invalid JSON-RPC message during {method}"
                )
            if "method" in message:
                await self._agent_message(message, collect=method == "session/prompt")
                continue
            if type(message.get("id")) is not int or message["id"] != self.request_id:
                raise ValueError(
                    f"ACP returned an unexpected response ID during {method}"
                )
            error = message.get("error")
            if error is not None:
                code = error.get("code") if isinstance(error, dict) else None
                hint = " Sign in through the agent first." if code == -32000 else ""
                code_text = f" ({code})" if type(code) is int else ""
                raise ValueError(f"ACP {method} failed{code_text}.{hint}")
            result = message.get("result")
            if not isinstance(result, dict):
                raise ProtocolError(f"ACP returned an invalid result during {method}")
            return result

    async def _session_request(self, method: str, **params: object) -> dict[str, Any]:
        return await self.request(
            f"session/{method}", {"sessionId": self.session_id, **params}
        )

    async def _agent_message(self, message: dict[str, Any], *, collect: bool) -> None:
        method = message["method"]
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if "id" in message:
            if method == "session/request_permission":
                option = _select(params.get("options"), "optionId", kind="reject_once")
                outcome = {"outcome": "cancelled"}
                if option:
                    outcome = {"outcome": "selected", "optionId": option["optionId"]}
                reply = {"result": {"outcome": outcome}}
            else:
                reply = {
                    "error": {"code": -32601, "message": "Client tools are disabled"}
                }
            await self.send({"id": message["id"], **reply})
            return
        if (
            not collect
            or method != "session/update"
            or params.get("sessionId") != self.session_id
        ):
            return
        match params.get("update"):
            case {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": str(text)},
            } as update:
                pass
            case _:
                return
        self.chunk_bytes += len(text.encode("utf-8"))
        if self.chunk_bytes > MAX_OUTPUT_BYTES:
            raise ValueError("ACP response exceeds the output limit")
        message_id = update.get("messageId")
        if isinstance(message_id, str) and message_id != self.message_id:
            self.chunks.clear()
            self.message_id = message_id
        self.chunks.append(text)


async def prompt(
    process: asyncio.subprocess.Process, cwd: str, text: str, options: RunnerOptions
) -> str:
    client = ACP(process)
    initialized = await client.request(
        "initialize",
        {
            "protocolVersion": 1,
            "clientCapabilities": {},
            "clientInfo": {"name": "workflow-audit", "version": "0.1.0"},
        },
    )
    version = initialized.get("protocolVersion")
    if type(version) is not int or version != 1:
        raise ValueError("The ACP agent must support protocol version 1")
    session = await client.request("session/new", {"cwd": cwd, "mcpServers": []})
    session_id = session.get("sessionId")
    if not isinstance(session_id, str) or not session_id:
        raise ValueError(
            "ACP session/new returned no session ID. Check the agent's sign-in."
        )
    client.session_id = session_id
    for category, value in (
        ("model", options.model),
        ("thought_level", options.effort),
    ):
        if value is None:
            continue
        selector = {"type": "select", "category": category}
        selected = _select(session.get("configOptions"), "id", **selector)
        if selected:
            if selected.get("currentValue") == value:
                continue
            session.update(
                await client._session_request(
                    "set_config_option", configId=selected["id"], value=value
                )
            )
            updated = _select(session.get("configOptions"), "id", **selector)
            if updated.get("currentValue") != value:
                raise ValueError(f"ACP did not apply the requested {category}")
            continue
        models = session.get("models")
        if category != "model" or not isinstance(models, dict):
            raise ValueError(
                f"ACP agent has no {category} selector. Set its default or remove the override."
            )
        if models.get("currentModelId") != value:
            await client._session_request("set_model", modelId=value)
    result = await client._session_request(
        "prompt", prompt=[{"type": "text", "text": text}]
    )
    if result.get("stopReason") != "end_turn":
        raise ValueError(
            "ACP did not complete the prompt. Check the agent's quota and settings."
        )
    return "".join(client.chunks)
