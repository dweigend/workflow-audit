"""Extract privacy-safe adapter telemetry."""

from __future__ import annotations

import posixpath
import re
import shlex
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import TypedDict
from urllib.parse import unquote, urlsplit

from ._values import array, digest, obj, string, strings

INSTRUCTIONS = frozenset({"AGENTS.md", "CLAUDE.md", "GEMINI.md", "ORCHESTRATOR.md"})
_LOCK_NAMES = {
    "package-lock.json",
    "npm-shrinkwrap.json",
    "pnpm-lock.yaml",
    "bun.lockb",
    "go.sum",
    "packages.lock.json",
}
_ASSET_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".svg",
    ".woff",
    ".woff2",
    ".ttf",
    ".ico",
    ".pdf",
    ".mp4",
    ".mp3",
}


def text_hash(text: str) -> str:
    return sha256(text.encode("utf-8", errors="replace")).hexdigest()


def classify_file(rel_path: str) -> str:
    path = PurePosixPath(rel_path.lower())
    parts, name = set(path.parts[:-1]), path.name
    if name.endswith(".lock") or name in _LOCK_NAMES:
        return "lock"
    if parts & {
        "dist",
        "build",
        "generated",
        "vendor",
        "node_modules",
        "__pycache__",
        ".svelte-kit",
    } or name.endswith(
        (
            ".generated.ts",
            ".gen.ts",
            ".min.css",
            ".min.js",
            ".map",
            ".g.dart",
            ".pb.go",
            "_pb2.py",
            ".snap",
        )
    ):
        return "generated"
    if path.suffix in _ASSET_EXTENSIONS:
        return "assets"
    if parts & {"migrations", "alembic"}:
        return "migration"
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


_REVIEW_ROUND = re.compile(r"\bR([1-9]\d*)\b", re.IGNORECASE)
_REVIEWER_FAMILY = re.compile(r"\b(?:astra|fable|opus|sonnet|sol|neon)\b")
_REVIEW_TITLE_LABELS = re.compile(
    r"\b(?:round|runde|seat|sitz)\s*[-#:]?\s*\d+\b"
    r"|\b(?:code review|re[- ]?review|read[- ]only|follow[- ]up)\b"
)
_REVIEW_TITLE_STOP = {
    "review",
    "reviews",
    "reviewer",
    "audit",
    "council",
    "round",
    "runde",
    "seat",
    "sitz",
    "final",
    "check",
    "recheck",
    "der",
    "die",
    "das",
    "für",
    "the",
    "of",
    "for",
}
_ROUND_WINDOW_MS = 10 * 60_000
_CHAIN_TIMEOUT_MS = 12 * 60 * 60_000


@dataclass(frozen=True)
class Review:
    thread_id: str
    parent_thread_id: str | None
    title: str | None
    reviewer_model: str | None
    started_ms: int | None
    completed_ms: int | None
    verdict: str
    blocker_count: int | None
    closed_ms: int

    @property
    def marker(self) -> int | None:
        match = _REVIEW_ROUND.search(self.title or "")
        # Round indices are SQLite integers.
        return int(match[1]) if match and len(match[1]) <= 18 else None

    @property
    def reviewer_key(self) -> str:
        model = (self.reviewer_model or "").strip().casefold()
        family = _REVIEWER_FAMILY.search(model) or _REVIEWER_FAMILY.search(
            (self.title or "").casefold()
        )
        return (
            family[0]
            if family
            else (
                re.sub(r"[-_.](?:minimal|low|medium|high|xhigh|max|ultra)$", "", model)
                or "unknown"
            )
        )

    @property
    def package_tokens(self) -> frozenset[str]:
        title = _REVIEW_ROUND.sub(" ", (self.title or "").casefold())
        title = _REVIEW_TITLE_LABELS.sub(" ", _REVIEWER_FAMILY.sub(" ", title))
        return frozenset(re.findall(r"[^\W_]+", title)) - _REVIEW_TITLE_STOP


def _package_cluster(
    tokens: frozenset[str], anchors: list[frozenset[str]]
) -> frozenset[str]:
    if not tokens:
        return tokens
    # Keep the first title as each package's reference. An ambiguous later title
    # can join the closest package without joining two previously distinct ones.
    similarity, anchor = max(
        ((len(tokens & anchor) / len(tokens | anchor), anchor) for anchor in anchors),
        key=lambda item: item[0],
        default=(0.0, tokens),
    )
    if similarity >= 0.5:
        return anchor
    anchors.append(tokens)
    return tokens


def _review_batches(reviews: list[Review]) -> Iterator[tuple[list[Review], int | None]]:
    batch: list[Review] = []
    start = marker = None
    for review in reviews:
        at, explicit = review.started_ms, review.marker
        if batch and (
            at is None
            or start is None
            or at - start > _ROUND_WINDOW_MS
            or (explicit is not None and marker is not None and explicit != marker)
        ):
            yield batch, marker
            batch, marker = [], None
        if not batch:
            start = at
        batch.append(review)
        if explicit is not None:
            marker = explicit
    if batch:
        yield batch, marker


def _chain_outcome(reviews: list[Review], latest_ms: int) -> str:
    if any(review.verdict == "clean" for review in reviews):
        return "clean"
    ended = max(review.completed_ms or review.started_ms or 0 for review in reviews)
    closed = max(review.closed_ms for review in reviews)
    if ended and (closed > ended or latest_ms - ended > _CHAIN_TIMEOUT_MS):
        return "closed_unclean"
    return "open"


def _new_blockers(review: Review, has_prior_round: bool) -> int | None:
    if review.verdict not in {"clean", "blocker"} or review.blocker_count is None:
        return None
    return int(
        has_prior_round and review.verdict == "blocker" and review.blocker_count > 0
    )


type ReviewChainRow = tuple[str, str, int, str, str, int | None, str]


def review_chain_rows(
    reviews: Iterable[Review], latest_ms: int
) -> Iterator[ReviewChainRow]:
    """Derive review chains in chronological order, with thread ID breaking ties."""
    anchors: dict[tuple[str | None, str | None], list[frozenset[str]]] = defaultdict(
        list
    )
    chains: dict[
        tuple[tuple[str | None, str | None], frozenset[str], str], list[Review]
    ] = defaultdict(list)
    for review in sorted(
        reviews,
        key=lambda row: (row.started_ms is None, row.started_ms or 0, row.thread_id),
    ):
        scope = (
            (review.parent_thread_id, None)
            if review.parent_thread_id
            else (None, review.thread_id)
        )
        package = _package_cluster(review.package_tokens, anchors[scope])
        chains[scope, package, review.reviewer_key].append(review)
    for (scope, package, reviewer), chain in chains.items():
        chain_id = digest([scope, sorted(package), reviewer])
        outcome = _chain_outcome(chain, latest_ms)
        inferred = "package_heuristic" if package and scope[0] else "parent_fallback"
        highest = 0
        first = None
        for batch, marker in _review_batches(chain):
            number = marker if marker is not None else highest + 1
            has_prior_round = first is not None and first < number
            for review in batch:
                source = "marker" if review.marker is not None else inferred
                yield (
                    review.thread_id,
                    chain_id,
                    number,
                    source,
                    reviewer,
                    _new_blockers(review, has_prior_round),
                    outcome,
                )
            highest = max(highest, number)
            first = min(first, number) if first is not None else number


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


_VERIFY_EXECUTABLES = {
    "pytest": "test",
    "vitest": "test",
    "jest": "test",
    "playwright": "test",
    "svelte-check": "typecheck",
    "mypy": "typecheck",
    "pyright": "typecheck",
    "ruff": "lint",
    "eslint": "lint",
    "fallow": "lint",
    "clippy": "lint",
    "biome": "lint",
}
_PACKAGE_SCRIPTS = {
    "test": "test",
    "build": "build",
    "typecheck": "typecheck",
    "lint": "lint",
}
_VERIFY_SUBCOMMANDS = {
    ("cargo", "test"): "test",
    ("cargo", "build"): "build",
    ("cargo", "clippy"): "lint",
    ("go", "test"): "test",
    ("vite", "build"): "build",
    ("uv", "build"): "build",
    ("ty", "check"): "typecheck",
}
_COMMAND_TOOLS = {
    "bash",
    "command_execution",
    "exec_command",
    "run_command",
    "shell",
    "shell_command",
}


def tool_command(tool_name: str | None, args: object) -> object:
    """Extract the invocation from a command tool's arguments."""
    if not tool_name or tool_name.casefold().rsplit(".", 1)[-1] not in _COMMAND_TOOLS:
        return None
    if isinstance(args, dict):
        return args.get("cmd", args.get("command", args.get("CommandLine")))
    return args


def _verification_invocation(argv: list[str], depth: int) -> str | None:
    if not argv or depth == 0:
        return None
    executable, *args = argv
    name = PurePosixPath(executable).name.removesuffix(".exe")
    if name in {"env", "command", "exec", "sudo", "time"} or re.match(r"^\w+=", name):
        return _verification_invocation(args, depth - 1)
    if (
        name in {"sh", "bash", "zsh", "dash"}
        and len(args) >= 2
        and args[0].startswith("-")
        and "c" in args[0]
    ):
        return _verification_command(args[1], depth - 1)
    if re.fullmatch(r"python(?:3(?:\.\d+)?)?", name) and args[:1] == ["-m"]:
        return _verification_invocation(args[1:], depth - 1)
    if name in {"npx", "bunx", "uvx"}:
        return _verification_invocation(
            args[1:] if args[:1] in (["-y"], ["--yes"]) else args, depth - 1
        )
    if not args:
        return _VERIFY_EXECUTABLES.get(name) or ("typecheck" if name == "tsc" else None)
    subcommand = args[0]
    if (name, subcommand) in {
        ("uv", "run"),
        ("bun", "x"),
        ("pnpm", "exec"),
        ("npm", "exec"),
    }:
        return _verification_invocation(args[1:], depth - 1)
    if name in {"bun", "npm", "pnpm", "yarn"}:
        script = args[1] if subcommand == "run" and len(args) > 1 else subcommand
        return _PACKAGE_SCRIPTS.get(script)
    if name == "tsc":
        return "build" if {"-b", "--build"} & set(args) else "typecheck"
    if name == "playwright" and subcommand in {
        "install",
        "install-deps",
        "uninstall",
        "codegen",
        "show-report",
    }:
        return None
    return _VERIFY_SUBCOMMANDS.get((name, subcommand)) or _VERIFY_EXECUTABLES.get(name)


def _verification_command(command: object, depth: int) -> str | None:
    segments = (
        _command_segments(command) if isinstance(command, str) else [strings(command)]
    )
    return next(
        (kind for argv in segments if (kind := _verification_invocation(argv, depth))),
        None,
    )


def classify_verify_kind(tool_name: str | None, command: object = None) -> str | None:
    """Return the first recognized verification invocation in a tool call."""
    if command is not None:
        return _verification_command(command, 8)
    return _verification_invocation([tool_name.casefold()], 1) if tool_name else None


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
