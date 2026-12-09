"""Shared extraction and recording of privacy-safe adapter telemetry."""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass
from difflib import SequenceMatcher
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, TypedDict
from urllib.parse import unquote, urlsplit

from ._values import array, digest, obj, string, strings

if TYPE_CHECKING:
    from ._store import Span, Store

INSTRUCTIONS = frozenset({"AGENTS.md", "CLAUDE.md", "GEMINI.md", "ORCHESTRATOR.md"})


def text_hash(text: str) -> str:
    return sha256(text.encode("utf-8", errors="replace")).hexdigest()


def classify_file(rel_path: str) -> str:
    path = PurePosixPath(rel_path.lower())
    parts, name = set(path.parts[:-1]), path.name
    if parts & {
        "dist",
        "build",
        "generated",
        "vendor",
        "node_modules",
        "__pycache__",
        ".svelte-kit",
    } or name.endswith((".lock", ".generated.ts", ".min.js", ".gen.ts")):
        return "generated"
    if parts & {"tests", "test", "__tests__", "fixtures", "spec", "specs"} or re.search(
        r"^test_|_test\.|\.(?:test|spec)\.", name
    ):
        return "test"
    if parts & {"i18n", "l10n", "locale", "locales", "translations"} or path.suffix in {
        ".po",
        ".pot",
        ".mo",
    }:
        return "i18n"
    if parts & {"docs", "doc", "$instructions", "$skills"} or path.suffix in {
        ".md",
        ".mdx",
        ".rst",
        ".adoc",
    }:
        return "docs"
    if (
        parts & {".github", ".config", "config", "configs"}
        or path.suffix in {".toml", ".ini", ".cfg", ".yaml", ".yml", ".json"}
        or ".config." in name
        or name.startswith(".env")
        or name in {"dockerfile", "makefile", ".gitignore"}
    ):
        return "config"
    return "prod"


def normalize_rel_path(
    raw_path: str | PurePosixPath, workspace_root: str | PurePosixPath | None = None
) -> str:
    raw = str(raw_path).replace("\\", "/")
    if raw.startswith("file://"):
        uri = urlsplit(raw)
        raw = (
            unquote(uri.path)
            if uri.netloc in ("", "localhost")
            else "//" + uri.netloc + unquote(uri.path)
        )
    path = posixpath.normpath(raw)
    root = (
        posixpath.normpath(str(workspace_root).replace("\\", "/"))
        if workspace_root
        else None
    )
    if (
        root
        and root.startswith("/")
        and (
            not root.lstrip("/")
            or PurePosixPath("/" + root.lstrip("/")) in Path.home().parents
        )
    ):
        root = None
    if root and (root.startswith("/") or re.match(r"^[A-Za-z]:/", root)):
        prefix = root.rstrip("/") + "/"
        if path == root:
            return "."
        if path.startswith("../"):
            path = posixpath.normpath(posixpath.join(root, path))
        if path.startswith(prefix):
            relative = path.removeprefix(prefix)
            if not relative.startswith(("home/", "Users/")):
                return relative
    if not (
        path.startswith(("/", "~/", "../"))
        or path in {"~", ".."}
        or re.match(r"^[A-Za-z]:", path)
    ):
        return path
    parts = PurePosixPath(path).parts
    name = parts[-1] if parts and parts[-1] not in {"/", "//"} else "_"
    if name == "SKILL.md" and len(parts) > 2:
        return f"$skills/{parts[-2]}/SKILL.md"
    if name in INSTRUCTIONS:
        return f"$instructions/{name}"
    return f"$external/{text_hash(path)[:8]}/{name}"


_TIMESTAMP = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
)
_VOLATILE = (
    (_TIMESTAMP, "<time>"),
    (
        re.compile(r"\b[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}\b", re.IGNORECASE),
        "<id>",
    ),
    (
        re.compile(
            r"(?<![\w/])(?:[A-Za-z]:[/\\]|~?/|\.{1,2}/)?[\w.~-]+(?:[/\\][^\s:'\"<>|,;()\[\]{}]+)+|(?<!\w)(?:[A-Za-z]:[/\\]|~?/)[^\s:'\"<>|,;()\[\]{}]+"
        ),
        "<path>",
    ),
    (re.compile(r"\b[\w.-]+\.[\w]+(?=:\d+(?::\d+)?\b)"), "<path>"),
    (
        re.compile(
            r"\b(?=[\da-f]{7,64}\b)(?=[\da-f]*[a-f])[\da-f]{7,64}\b|\b[\da-f]{32,64}\b",
            re.IGNORECASE,
        ),
        "<sha>",
    ),
    (
        re.compile(
            r"(?<=\S):\d+(?::\d+)?\b|\bline \d+(?:,? col(?:umn)? \d+)?\b", re.IGNORECASE
        ),
        "<line>",
    ),
    (re.compile(r"(\bpid[\s:=#]*|\bprocess\s+)\d+\b", re.IGNORECASE), r"\1<pid>"),
)
_GENERIC_ERRORS = {
    "tool_error",
    "error",
    "failed",
    "failure",
    "invalid",
    "unknown",
    "completed",
}
_EXIT = re.compile(
    r"(?im)\b(?:exit(?:ed with)? (?:code|status)|exit_code)[:= ]+(-?\d+)\b"
)


def normalize_error_hash(
    message: str | None, exit_code: int | None = None, error_type: str | None = None
) -> str | None:
    message = message or ""
    if message.strip().lower() in _GENERIC_ERRORS:
        message = ""
    if error_type and error_type.lower() in _GENERIC_ERRORS:
        error_type = None
    for pattern, replacement in _VOLATILE:
        message = pattern.sub(replacement, message)
    message = " ".join(message.split())
    if not message and exit_code is None and not error_type:
        return None
    return digest([message, exit_code, error_type])


def result_exit_code(text: str | None, code: object = None) -> int | None:
    if type(code) is int and -(2**31) <= code < 2**31:
        return code
    match = _EXIT.search(text or "")
    return int(match[1]) if match and len(match[1]) <= 10 else None


def diff_stats_and_hash(
    diff_or_old_new: str | tuple[str, str],
) -> tuple[int, int, str]:
    if isinstance(diff_or_old_new, tuple):
        old, new = (entry.splitlines(keepends=True) for entry in diff_or_old_new)
        if not old or not new:
            added, deleted = len(new), len(old)
        else:
            changes = SequenceMatcher(None, old, new).get_opcodes()
            added = sum(j2 - j1 for tag, _, _, j1, j2 in changes if tag != "equal")
            deleted = sum(i2 - i1 for tag, i1, i2, _, _ in changes if tag != "equal")
        return added, deleted, digest(diff_or_old_new)
    added = deleted = 0
    in_hunk = False
    for line in diff_or_old_new.splitlines():
        if line.startswith(("diff ", "*** Update File:", "*** End Patch")):
            in_hunk = False
        elif line.startswith(("@@", "*** Add File:", "*** Delete File:")):
            in_hunk = True
        elif in_hunk:
            added += line.startswith("+")
            deleted += line.startswith("-")
    return added, deleted, text_hash(diff_or_old_new)


class ResultFields(TypedDict, total=False):
    result_chars: int
    result_tokens_est: int
    result_hash: str
    result_repr: str


def result_fields(text: str | None, repr_kind: str = "transcript") -> ResultFields:
    if text is None:
        return {}
    chars = len(text)
    return {
        "result_chars": chars,
        "result_tokens_est": (chars + 3) // 4,
        "result_hash": text_hash(text),
        "result_repr": repr_kind,
    }


@dataclass(frozen=True)
class TranscriptEvent:
    store: Store
    thread_id: str
    harness: str
    at: int
    locator: str

    def span(self, span_id: str, kind: str) -> Span:
        from ._store import Span

        return Span(span_id, self.thread_id, self.harness, kind, self.at, self.locator)

    def files(self, span_id: str, root: str | None) -> ToolFiles:
        return ToolFiles(self.store, span_id, self.thread_id, root)


@dataclass(frozen=True)
class ToolCompletion:
    body: str | None
    exit_code: int | None
    failed: bool
    detail: str | None = None
    error_type: str | None = None
    representation: str = "transcript"

    @property
    def error_hash(self) -> str | None:
        if self.failed:
            return normalize_error_hash(self.detail, self.exit_code, self.error_type)
        return None

    @property
    def fields(self) -> ResultFields:
        return result_fields(self.body, self.representation)

    def finish(self, store: Store, span_id: str, at: int) -> None:
        store.finish_tool(
            span_id, at, self.error_hash, exit_code=self.exit_code, **self.fields
        )


type FileStats = tuple[int | None, int | None, str | None]


@dataclass(frozen=True)
class ToolFiles:
    store: Store
    span_id: str
    thread_id: str
    root: str | None

    def record(self, path: str, op: str, stats: FileStats | None = None) -> None:
        # The store owns path redaction and the stable file operation ID.
        self.store.file_op(self.span_id, self.thread_id, path, op, self.root, stats)

    def patch(self, path: str, op: str, patch: str | tuple[str, str] | None) -> None:
        self.record(path, op, diff_stats_and_hash(patch) if patch else None)

    def command(self, command: str, harness: str, at: int | None) -> None:
        self.store.clear_file_ops(self.span_id, "read")
        for path in command_reads(command):
            self.record(path, "read")
        if at is not None and is_worktree_command(command):
            self.store.thread(
                self.thread_id, harness, at, at, worktree_trigger="git_worktree_add"
            )

    def read(self, path: str, harness: str, *, loaded: bool) -> None:
        self.record(path, "read")
        if loaded and (skill := skill_path_name(path)) is not None:
            self.store.provenance(self.thread_id, harness, loaded=[skill])


def skill_path_name(path: str) -> str | None:
    file = PurePosixPath(path)
    return file.parent.name if file.name == "SKILL.md" else None


def output_text(value: object) -> str | None:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        texts = [text for block in value if (text := output_text(block)) is not None]
        return "\n".join(texts) if texts or not value else None
    record = obj(value)
    for key in (
        "text",
        "content",
        "message",
        "file",
        "structuredContent",
        "error",
        "output",
    ):
        if key in record and (text := output_text(record[key])) is not None:
            return text
    return None


def _command_segments(cmd: str) -> list[list[str]]:
    # These are heuristics for simple shell commands. Large or heredoc scripts
    # commonly contain arbitrary data and are unsuitable for shell inference.
    if len(cmd) > 16_384:
        return []
    lexer = shlex.shlex(cmd, posix=True, punctuation_chars=";&|<>\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    segments: list[list[str]] = [[]]
    comment = False
    try:
        for token in lexer:
            if token.startswith("#"):
                comment = True
            if comment and "\n" not in token:
                continue
            if not token.strip(";&|\n"):
                segments.append([])
                comment = False
            elif token.startswith("<<"):
                break
            else:
                segments[-1].append(token)
    except ValueError:
        return []
    return [segment for segment in segments if segment]


def is_worktree_command(cmd: str) -> bool:
    if "git" not in cmd or "worktree" not in cmd:
        return False
    for segment in _command_segments(cmd):
        while segment and (
            segment[0] in {"env", "command", "sudo", "exec"}
            or re.match(r"^\w+=", segment[0])
        ):
            segment = segment[1:]
        if not segment or PurePosixPath(segment[0]).name != "git":
            continue
        args = iter(segment[1:])
        for arg in args:
            if arg in {
                "-C",
                "-c",
                "--git-dir",
                "--work-tree",
                "--namespace",
                "--config-env",
            }:
                next(args, None)
            elif not arg.startswith("-"):
                if arg == "worktree" and next(args, None) == "add":
                    return True
                break
    return False


def command_reads(cmd: str) -> list[str]:
    if not any(name in cmd for name in ("cat", "sed", "head", "tail")):
        return []
    reads: list[str] = []
    for name, *args in _command_segments(cmd):
        name = PurePosixPath(name).name
        if name not in {"sed", "head", "tail", "cat"} or "-i" in args:
            continue
        command_args = iter(args)
        sed_script = name == "sed"
        for arg in command_args:
            if arg in {">", ">>", "<", "<<"}:
                break
            if arg in {"-n", "-c", "--lines", "--bytes"} and name in {"head", "tail"}:
                next(command_args, None)
            elif arg in {"-e", "--expression"} and name == "sed":
                next(command_args, None)
                sed_script = False
            elif not arg.startswith("-"):
                if not sed_script and not re.search(r"[$*?\[\]\n]", arg):
                    reads.append(arg)
                sed_script = False
    return reads


def tool_path(args: object) -> str | None:
    record = obj(args)
    for key in ("file_path", "Path", "path", "filePath"):
        if path := string(record.get(key)):
            return path
    return None


def patch_lines(patch: object) -> str | None:
    hunks = array(patch)
    if hunks:
        return "\n".join(
            "@@\n" + "\n".join(strings(obj(hunk).get("lines"))) for hunk in hunks
        )
    return None
