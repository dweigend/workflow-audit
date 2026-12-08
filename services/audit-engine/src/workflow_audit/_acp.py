import asyncio
import json
from typing import Any

from .config import RunnerOptions
from .store import encode

MAX_OUTPUT_BYTES = 256 * 1024


class ProtocolError(ValueError):
    pass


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
            except (ValueError, UnicodeError) as error:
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

    async def _agent_message(self, message: dict[str, Any], *, collect: bool) -> None:
        method = message["method"]
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        if "id" in message:
            if method == "session/request_permission":
                options = params.get("options", [])
                denied = (
                    next(
                        (
                            option["optionId"]
                            for option in options
                            if isinstance(option, dict)
                            and option.get("kind") == "reject_once"
                            and isinstance(option.get("optionId"), str)
                        ),
                        None,
                    )
                    if isinstance(options, list)
                    else None
                )
                outcome = (
                    {"outcome": "selected", "optionId": denied}
                    if denied is not None
                    else {"outcome": "cancelled"}
                )
                await self.send({"id": message["id"], "result": {"outcome": outcome}})
            else:
                await self.send(
                    {
                        "id": message["id"],
                        "error": {
                            "code": -32601,
                            "message": "Client tools are disabled",
                        },
                    }
                )
            return
        if (
            not collect
            or method != "session/update"
            or params.get("sessionId") != self.session_id
        ):
            return
        update = params.get("update")
        if (
            not isinstance(update, dict)
            or update.get("sessionUpdate") != "agent_message_chunk"
        ):
            return
        content = update.get("content")
        if isinstance(content, dict) and content.get("type") == "text":
            text = content.get("text")
            if isinstance(text, str):
                self.chunk_bytes += len(text.encode("utf-8"))
                if self.chunk_bytes > MAX_OUTPUT_BYTES:
                    raise ValueError("ACP response exceeds the output limit")
                message_id = update.get("messageId")
                if isinstance(message_id, str) and message_id != self.message_id:
                    self.chunks.clear()
                    self.message_id = message_id
                self.chunks.append(text)


def _option(session: dict[str, Any], category: str) -> dict[str, Any] | None:
    options = session.get("configOptions")
    if not isinstance(options, list):
        return None
    return next(
        (
            option
            for option in options
            if isinstance(option, dict)
            and option.get("type") == "select"
            and option.get("category") == category
            and isinstance(option.get("id"), str)
        ),
        None,
    )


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
        selected = _option(session, category)
        if selected is not None:
            if selected.get("currentValue") != value:
                configured = await client.request(
                    "session/set_config_option",
                    {
                        "sessionId": session_id,
                        "configId": selected["id"],
                        "value": value,
                    },
                )
                session.update(configured)
                updated = _option(session, category)
                if updated is None or updated.get("currentValue") != value:
                    raise ValueError(f"ACP did not apply the requested {category}")
        elif category == "model" and isinstance(session.get("models"), dict):
            if session["models"].get("currentModelId") != value:
                await client.request(
                    "session/set_model", {"sessionId": session_id, "modelId": value}
                )
        else:
            raise ValueError(
                f"ACP agent has no {category} selector. Set its default or remove the override."
            )
    result = await client.request(
        "session/prompt",
        {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
    )
    if result.get("stopReason") != "end_turn":
        raise ValueError(
            "ACP did not complete the prompt. Check the agent's quota and settings."
        )
    return "".join(client.chunks)
