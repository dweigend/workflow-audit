import os
import re
import shlex
import subprocess
from bisect import bisect_left
from collections.abc import Callable, Iterator
from dataclasses import astuple, dataclass
from functools import cache, partial
from pathlib import Path
from typing import NamedTuple

from ._extract import classify_file, normalize_rel_path
from ._store import Store, recompute_review_chains, replace_columns, upsert
from ._values import Record, array, digest, encode, string
from ._workspace import workspace_hash

_COMMIT_FORMAT = "--format=%H%x00%ct%x00%P%x00%s"
_MERGE_SUBJECT = re.compile(
    r"Merge (?:remote-tracking )?branch '([^']+)'|Merge pull request #\d+ from \S+?/(\S+)$"
)


def git(path: Path, *args: str, stdin: str | None = None, required: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(path), *args],
        check=False,
        input=stdin,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        env={**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"},
    )
    if result.returncode and required:
        raise OSError(f"git {args[0]} failed for {path}: {result.stderr.strip()}")
    if result.returncode:
        return ""
    return result.stdout if "-z" in args else result.stdout.strip()


def _mainline(path: Path, configured: str | None) -> tuple[str, str]:
    candidates = (
        (configured,)
        if configured
        else (
            git(
                path,
                "symbolic-ref",
                "--quiet",
                "refs/remotes/origin/HEAD",
                required=False,
            ),
            "refs/heads/main",
            "refs/heads/master",
        )
    )
    for candidate in filter(None, candidates):
        if sha := git(
            path,
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{candidate}^{{commit}}",
            required=bool(configured),
        ):
            return candidate, sha
    return "", ""


def lane_command(command: str, root: str, cwd: str) -> str | None:
    """Keep only structured identifiers from a successful standalone Git command."""
    if "git " not in command or any(char in command for char in "\n;&|<>`$"):
        return None
    try:
        args = shlex.split(command)
    except ValueError:
        return None
    if not args or Path(args.pop(0)).name != "git":
        return None
    directory = Path(cwd)
    if args[:1] == ["-C"] and len(args) > 2:
        directory /= args[1]
        args = args[2:]
    location = workspace_hash(str(directory))
    repo = workspace_hash(root) if location == workspace_hash(cwd) else location
    if not repo:
        return None
    detail: Record = {"gitLaneRepoHash": repo}
    if len(args) == 3 and args[0] == "branch" and args[1] in {"-d", "-D", "--delete"}:
        detail.update(gitLaneKind="branch_deleted", branch=args[2])
    elif args[:2] == ["worktree", "remove"]:
        paths = [arg for arg in args[2:] if not arg.startswith("-")]
        if len(paths) != 1 or not (hashed := workspace_hash(str(directory / paths[0]))):
            return None
        detail.update(gitLaneKind="worktree_removed", pathHash=hashed)
    elif args[:2] == ["worktree", "add"]:
        # A named branch is certain when given with -b or -B.
        options = [arg for arg in args[2:] if arg not in {"-f", "--force"}]
        if len(options) not in {3, 4} or options[0] not in {"-b", "-B"}:
            return None
        if not (hashed := workspace_hash(str(directory / options[2]))):
            return None
        detail.update(gitLaneKind="created", branch=options[1], pathHash=hashed)
    else:
        return None
    if (branch := string(detail.get("branch"))) and (
        branch.startswith("-") or not re.fullmatch(r"[\w./-]+", branch)
    ):
        return None
    return encode(detail)


def _known_tips(path: Path, previous: Record) -> list[str]:
    return [
        tip
        for value in array(previous.get("tips"))
        if (tip := string(value))
        and git(path, "cat-file", "-t", tip, required=False) == "commit"
    ]


def _mainline_changes(store: Store, path: Path, previous: str, main: str) -> None:
    if main and previous == main:
        return
    known = (
        main
        and previous
        and git(path, "cat-file", "-t", previous, required=False) == "commit"
    )
    if not known:
        store.db.execute(
            "UPDATE git_commits SET is_mainline=0 WHERE repo_key=? AND is_mainline=1",
            (store.source_id,),
        )
    ranges = [(0, previous, f"^{main}")] if known else []
    if main:
        ranges.append((1, main, f"^{previous}" if known else ""))
    for flag, start, exclude in ranges:
        revisions = [start, exclude] if exclude else [start]
        shas = git(path, "rev-list", *revisions).splitlines()
        store.db.executemany(
            "UPDATE git_commits SET is_mainline=? WHERE repo_key=? AND commit_sha=?",
            ((flag, store.source_id, sha) for sha in shas),
        )


def collect(
    store: Store, path: Path, configured_mainline: str | None, previous: Record
) -> Record:
    branch = git(path, "symbolic-ref", "--quiet", "--short", "HEAD", required=False)
    head = git(path, "rev-parse", "--verify", "HEAD^{commit}", required=False)
    mainline, main = _mainline(path, configured_mainline)
    ref_output = git(
        path,
        "for-each-ref",
        "--format=%(refname) %(objectname)",
        "refs/heads",
        "refs/remotes",
    )
    refs = dict(line.split(" ", 1) for line in ref_output.splitlines())
    worktrees = _worktrees(path)
    tips = sorted(
        (set(refs.values()) | {item.head for item in worktrees} | {head, main}) - {""}
    )
    root = worktrees[0].location if worktrees else None
    main_branch = mainline.removeprefix("refs/heads/").removeprefix(
        "refs/remotes/origin/"
    )
    _branch_lanes(store, path, main, main_branch, refs, worktrees, root)
    cursor = {"tips": tips, "main": main}
    if cursor == previous:
        recompute_review_chains(store.db)
        return cursor
    excluded = [f"^{tip}" for tip in _known_tips(path, previous)]
    if root is None and tips:
        root = workspace_hash(
            git(path, "rev-parse", "--show-toplevel", required=False) or str(path)
        )
    if head and branch:
        _new_commits(store, path, [head, *excluded], branch, root)
        excluded.append(f"^{head}")
    if tips:
        _new_commits(store, path, [*tips, *excluded], None, root)
    _mainline_changes(store, path, string(previous.get("main")) or "", main)
    recompute_review_chains(store.db)
    return cursor


@dataclass
class Lane:
    repo_key: str
    lane_id: str
    branch: str | None = None
    base_sha: str | None = None
    head_sha: str | None = None
    worktree_path_hash: str | None = None
    created_at_ms: int | None = None
    merged_at_ms: int | None = None
    branch_deleted_at_ms: int | None = None
    worktree_removed_at_ms: int | None = None
    status: str = "still_open"
    commit_count: int = 0
    net_loc: int | None = None
    is_read_only: int | None = None
    thread_id: str | None = None

    def observe_head(self, head: str | None) -> None:
        if head and head != self.head_sha:
            self.head_sha, self.merged_at_ms = head, None


@dataclass(frozen=True)
class Worktree:
    location: str | None
    head: str
    branch: str | None


def _worktrees(path: Path) -> list[Worktree]:
    entries: list[Worktree] = []
    for stanza in git(path, "worktree", "list", "--porcelain", "-z").split("\0\0"):
        lines = stanza.split("\0")
        fields = dict(line.split(" ", 1) for line in lines if " " in line)
        if "worktree" in fields and "bare" not in lines:
            entries.append(
                Worktree(
                    workspace_hash(fields["worktree"]),
                    fields.get("HEAD", ""),
                    fields["branch"].removeprefix("refs/heads/")
                    if fields.get("branch")
                    else None,
                )
            )
    return entries


def _branch_creation(path: Path, branch: str) -> tuple[str | None, int | None]:
    log = git(
        path,
        "reflog",
        "show",
        "--date=unix",
        "--format=%H%x00%gD%x00%gs",
        f"refs/heads/{branch}",
        required=False,
    )
    if log:
        sha, selector, action = log.splitlines()[-1].split("\0", 2)
        if action.lower().startswith("branch: created from") and (
            match := re.search(r"@\{(\d+)\}$", selector)
        ):
            return sha, int(match[1]) * 1000
    return None, None


def _lane_threads(store: Store, root: str | None) -> dict[str, tuple[str, int | None]]:
    return {
        row[0]: (row[1], row[2])
        for row in store.db.execute(
            """WITH linked AS (
                 SELECT t.branch,t.thread_id,t.worktree_flag,t.updated_at_ms,
                        EXISTS (SELECT 1 FROM span_file_ops f JOIN spans s USING(span_id)
                                WHERE f.thread_id=t.thread_id AND f.op<>'read'
                                  AND s.kind<>'checkpoint') AS writes,
                        EXISTS (SELECT 1 FROM review_outcomes o WHERE o.thread_id=t.thread_id) AS review,
                        p.thread_id IS NULL OR p.branch IS NOT t.branch AS independent
                 FROM threads t LEFT JOIN threads p ON p.thread_id=t.parent_thread_id
                 WHERE t.workspace_root_hash=? AND t.branch IS NOT NULL
               ), ranked AS (
                 SELECT *,max(writes) OVER branch_rows AS any_writes,max(review) OVER branch_rows AS any_review,
                        row_number() OVER (PARTITION BY branch ORDER BY
                          worktree_flag DESC,writes DESC,independent DESC,updated_at_ms DESC,thread_id) AS position
                 FROM linked WINDOW branch_rows AS (PARTITION BY branch)
               )
               SELECT r.branch,r.thread_id,CASE WHEN any_writes THEN 0 WHEN any_review THEN 1 END
               FROM ranked r WHERE position=1""",
            (root,),
        )
    }


@dataclass(frozen=True)
class Commit:
    sha: str
    at: int
    parents: list[str]
    subject: str


def _log(path: Path, *args: str, stdin: str | None = None) -> Iterator[Commit]:
    output = git(path, "log", _COMMIT_FORMAT, *args, stdin=stdin)
    for line in output.split("\n") if output else ():
        sha, seconds, parents, subject = line.split("\0", 3)
        yield Commit(sha, int(seconds) * 1000, parents.split(), subject)


def _integration(history: list[Commit]) -> tuple[dict[str, Commit], dict[str, Commit]]:
    named, by_head = {}, {}
    for commit in history:
        if len(commit.parents) != 2:
            continue
        by_head.setdefault(commit.parents[1], commit)
        if match := _MERGE_SUBJECT.match(commit.subject):
            named[match[1] or match[2]] = commit
    return named, by_head


def _lane_history(
    path: Path,
    lane: Lane,
    main: str,
    history: list[Commit],
    merge: Commit | None,
    merge_base: Callable[[str, str], str],
    *,
    branch_exists: bool,
) -> None:
    if branch_exists and lane.branch and lane.created_at_ms is None:
        base, created = _branch_creation(path, lane.branch)
        lane.base_sha = base or lane.base_sha
        lane.created_at_ms = created
    if merge and lane.head_sha in (None, merge.parents[1]):
        parent, lane.head_sha = merge.parents
        lane.merged_at_ms = merge.at
        lane.base_sha = lane.base_sha or merge_base(parent, lane.head_sha) or None
    if not lane.head_sha or not main:
        return
    if not lane.base_sha:
        base = merge_base(main, lane.head_sha)
        if base and base != lane.head_sha:
            lane.base_sha = base
    if not lane.base_sha:
        return
    count_text = git(
        path, "rev-list", "--count", f"{lane.base_sha}..{lane.head_sha}", required=False
    )
    if not count_text:
        return
    lane.commit_count = int(count_text)
    if lane.commit_count == 0:
        lane.merged_at_ms, lane.net_loc = None, 0
        return
    diff = git(
        path,
        "diff",
        "--numstat",
        "--no-renames",
        lane.base_sha,
        lane.head_sha,
        "--",
        required=False,
    )
    lane.net_loc = sum(
        int(a) - int(d)
        for a, d, _ in (line.split("\t", 2) for line in diff.splitlines())
        if a.isdecimal() and d.isdecimal()
    )
    head = lane.head_sha

    def contains(sha: str) -> bool:
        return merge_base(head, sha) == head

    if contains(main):
        index = bisect_left(history, True, key=lambda commit: contains(commit.sha))
        lane.merged_at_ms = (
            history[index].at if index < len(history) else lane.merged_at_ms
        )
    else:
        lane.merged_at_ms = None


def _branch_lanes(
    store: Store,
    path: Path,
    main: str,
    main_branch: str,
    refs: dict[str, str],
    worktrees: list[Worktree],
    root: str | None,
) -> None:
    lanes = {
        row["lane_id"]: Lane(**dict(row))
        for row in store.db.execute(
            "SELECT * FROM git_branch_lanes WHERE repo_key=?", (store.source_id,)
        )
    }
    branches = {
        ref.removeprefix("refs/heads/"): sha
        for ref, sha in refs.items()
        if ref.startswith("refs/heads/")
    }
    branches.update(
        {
            item.branch: item.head
            for item in worktrees
            if item.branch and item.head.strip("0")
        }
    )
    attached = {item.branch: item.location for item in worktrees if item.branch}
    live_paths = {item.location for item in worktrees}
    thread_by_branch = _lane_threads(store, root)
    creations, deletions, removals = _lane_events(store, root)
    history = list(_log(path, "--first-parent", "--reverse", main)) if main else []
    merges, merged_heads = _integration(history)
    merge_base = cache(partial(git, path, "merge-base", required=False))
    named_heads = set(branches.values()) | {
        merge.parents[1] for merge in merges.values()
    }
    named_heads.update(
        head for lane in lanes.values() if lane.branch and (head := lane.head_sha)
    )
    anonymous_merges: dict[str, Commit] = {}
    for head, merge in merged_heads.items():
        lane_id = digest(["merged_head", head])
        if head not in named_heads:
            anonymous_merges[lane_id] = merge
        elif lanes.pop(lane_id, None):
            store.db.execute(
                "DELETE FROM git_branch_lanes WHERE repo_key=? AND lane_id=?",
                (store.source_id, lane_id),
            )
    known_paths = live_paths | {lane.worktree_path_hash for lane in lanes.values()}
    known_paths.update(location for _, location in creations.values())
    detached = {
        item.location: item.head
        for item in worktrees
        if item.location and not item.branch
    }
    detached.update(dict.fromkeys(removals.keys() - known_paths, ""))
    for location, head in detached.items():
        lane_id = digest(["worktree", location])
        lane = lanes.setdefault(lane_id, Lane(store.source_id, lane_id))
        lane.worktree_path_hash = location
        lane.observe_head(head)
    branch_names = (
        branches.keys()
        | thread_by_branch.keys()
        | merges.keys()
        | creations.keys()
        | deletions.keys()
    )
    for name in branch_names:
        lane_id = digest(["branch", name])
        lanes.setdefault(lane_id, Lane(store.source_id, lane_id, name)).observe_head(
            branches.get(name)
        )
    for lane_id, merge in anonymous_merges.items():
        lanes.setdefault(lane_id, Lane(store.source_id, lane_id)).observe_head(
            merge.parents[1]
        )

    saved_lanes = []
    for lane_id, lane in sorted(lanes.items()):
        name = lane.branch
        observed_start, observed_path = creations.get(name or "", (None, None))
        lane.worktree_path_hash = (
            attached.get(name or "") or observed_path or lane.worktree_path_hash
        )
        if name and (assignment := thread_by_branch.get(name)):
            lane.thread_id, lane.is_read_only = assignment
        if name != main_branch:
            merge = (
                merges.get(name) or merged_heads.get(lane.head_sha or "")
                if name
                else anonymous_merges.get(lane_id)
            )
            _lane_history(
                path,
                lane,
                main,
                history,
                merge,
                merge_base,
                branch_exists=name in branches,
            )
        lane.created_at_ms = lane.created_at_ms or observed_start
        deleted = deletions.get(name or "", 0)
        removed = removals.get(lane.worktree_path_hash or "", 0)
        if name in branches and lane.created_at_ms and deleted < lane.created_at_ms:
            lane.branch_deleted_at_ms = None
        elif name not in branches and deleted >= (lane.created_at_ms or 0):
            lane.branch_deleted_at_ms = deleted or lane.branch_deleted_at_ms
        if lane.worktree_path_hash in live_paths:
            lane.worktree_removed_at_ms = None
        elif removed >= (lane.created_at_ms or 0):
            lane.worktree_removed_at_ms = removed or lane.worktree_removed_at_ms
        if lane.merged_at_ms is not None:
            lane.status = "merged"
        elif name and name not in branches:
            lane.status = "branch_deleted"
        elif lane.worktree_path_hash and lane.worktree_path_hash not in live_paths:
            lane.status = "worktree_removed"
        else:
            lane.status = "still_open"
        saved_lanes.append(astuple(lane))
    store.db.executemany(
        "INSERT OR REPLACE INTO git_branch_lanes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        saved_lanes,
    )


def _lane_events(
    store: Store,
    root: str | None,
) -> tuple[dict[str, tuple[int, str]], dict[str, int], dict[str, int]]:
    creations: dict[str, tuple[int, str]] = {}
    deletions: dict[str, int] = {}
    removals: dict[str, int] = {}
    for kind, branch, path_hash, at in store.db.execute(
        """SELECT json_extract(detail,'$.gitLaneKind'),json_extract(detail,'$.branch'),
                  json_extract(detail,'$.pathHash'),at
           FROM (
             SELECT CASE WHEN json_valid(json_extract(s.span_json,'$.evidence[0].detail'))
                    THEN json_extract(s.span_json,'$.evidence[0].detail') END AS detail,
                    s.started_at_ms+coalesce(s.duration_ms,0) AS at
             FROM threads t CROSS JOIN spans s ON s.thread_id=t.thread_id
             WHERE t.workspace_root_hash=? AND s.tool_name='command_execution'
           )
           WHERE json_extract(detail,'$.gitLaneRepoHash')=? ORDER BY at""",
        (root, root),
    ):
        if kind == "created":
            creations[branch] = (at, path_hash)
        elif kind == "branch_deleted":
            deletions[branch] = at
        elif kind == "worktree_removed":
            removals[path_hash] = at
    return creations, deletions, removals


def _new_commits(
    store: Store, path: Path, revisions: list[str], branch: str | None, root: str | None
) -> None:
    for commit in _log(path, "--stdin", stdin="\n".join(revisions)):
        if store.includes(commit.at):
            _commit(store, path, commit, branch, root)


class FileChange(NamedTuple):
    rel_path: str
    file_class: str
    insertions: int | None
    deletions: int | None


def _numstat(path: Path, sha: str) -> list[FileChange]:
    output = git(
        path,
        "show",
        "--format=",
        "--numstat",
        "-z",
        "--find-renames",
        sha,
        "--",
    )
    if not output:
        return []
    fields = iter(output.rstrip("\0").split("\0"))
    changed = []
    for field in fields:
        added, deleted, name = field.split("\t", 2)
        if not name:  # NUL-delimited rename: keep the destination.
            next(fields)
            name = next(fields)
        rel_path = normalize_rel_path(name)
        changed.append(
            FileChange(
                rel_path,
                classify_file(rel_path),
                int(added) if added.isdecimal() else None,
                int(deleted) if deleted.isdecimal() else None,
            )
        )
    return changed


def _commit(
    store: Store, path: Path, commit: Commit, branch: str | None, root: str | None
) -> None:
    merge = len(commit.parents) > 1
    changed = [] if merge else _numstat(path, commit.sha)
    row: Record = {
        "repo_key": store.source_id,
        "commit_sha": commit.sha,
        "branch": branch,
        "committed_at_ms": commit.at,
        "is_revert": commit.subject.startswith('Revert "'),
        "files_changed": None if merge else len(changed),
        "repo_root_hash": root,
    }
    for prefix, kind in (("", None), ("prod_", "prod"), ("test_", "test")):
        entries = [file for file in changed if kind is None or file.file_class == kind]
        row[prefix + "insertions"] = (
            None if merge else sum(file.insertions or 0 for file in entries)
        )
        row[prefix + "deletions"] = (
            None if merge else sum(file.deletions or 0 for file in entries)
        )
    updates = replace_columns(
        row, "repo_key", "commit_sha", "branch", "committed_at_ms", "is_revert"
    )
    store.db.execute(upsert("git_commits", "repo_key, commit_sha", row, updates), row)
    store.db.execute(
        "DELETE FROM git_commit_files WHERE repo_key=? AND commit_sha=?",
        (store.source_id, commit.sha),
    )
    if merge:
        return
    store.db.executemany(
        """INSERT INTO git_commit_files VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(repo_key, commit_sha, rel_path) DO UPDATE SET
             file_class=excluded.file_class, insertions=excluded.insertions,
             deletions=excluded.deletions""",
        ((store.source_id, commit.sha, *entry) for entry in changed),
    )
