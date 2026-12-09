import os
import re
import shlex
import subprocess
from bisect import bisect_left
from dataclasses import astuple, dataclass
from pathlib import Path

from ._extract import classify_file, normalize_rel_path
from ._store import Store
from ._values import Record, array, digest, encode, string
from ._workspace import workspace_hash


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


def _mainline(path: Path, configured: str | None) -> str:
    if configured:
        git(
            path,
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{configured}^{{commit}}",
        )
        return configured
    remote = git(
        path, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", required=False
    )
    for candidate in (remote, "refs/heads/main", "refs/heads/master"):
        if candidate and git(
            path, "rev-parse", "--verify", f"{candidate}^{{commit}}", required=False
        ):
            return candidate
    return ""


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
    repo = workspace_hash(
        root
        if workspace_hash(str(directory)) == workspace_hash(cwd)
        else str(directory)
    )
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
    if known:
        for sha in git(path, "rev-list", previous, f"^{main}").splitlines():
            store.db.execute(
                "UPDATE git_commits SET is_mainline=0 WHERE repo_key=? AND commit_sha=?",
                (store.source_id, sha),
            )
    else:
        store.db.execute(
            "UPDATE git_commits SET is_mainline=0 WHERE repo_key=? AND is_mainline=1",
            (store.source_id,),
        )
    if main:
        for sha in git(
            path, "rev-list", main, *([f"^{previous}"] if known else [])
        ).splitlines():
            store.db.execute(
                "UPDATE git_commits SET is_mainline=1 WHERE repo_key=? AND commit_sha=?",
                (store.source_id, sha),
            )


def collect(
    store: Store, path: Path, configured_mainline: str | None, previous: Record
) -> Record:
    branch = git(path, "symbolic-ref", "--quiet", "--short", "HEAD", required=False)
    head = git(path, "rev-parse", "--verify", "HEAD^{commit}", required=False)
    mainline = _mainline(path, configured_mainline)
    main = (
        git(path, "rev-parse", "--verify", "--end-of-options", f"{mainline}^{{commit}}")
        if mainline
        else ""
    )
    refs = git(
        path,
        "for-each-ref",
        "--format=%(objectname) %(refname)",
        "refs/heads",
        "refs/remotes",
    )
    worktrees = _worktrees(path)
    tips = sorted(
        {entry.split(" ", 1)[0] for entry in refs.splitlines()}
        | {item[1] for item in worktrees if item[1]}
        | ({head, main} - {""})
    )
    root = workspace_hash(worktrees[0][0]) if worktrees else None
    main_branch = mainline.removeprefix("refs/heads/").removeprefix(
        "refs/remotes/origin/"
    )
    _branch_lanes(store, path, main, main_branch, refs, worktrees, root)
    cursor = {"tips": tips, "main": main}
    if cursor == previous:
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


def _worktrees(path: Path) -> list[tuple[str, str, str | None]]:
    entries = []
    for stanza in git(path, "worktree", "list", "--porcelain", "-z").split("\0\0"):
        fields = dict(line.split(" ", 1) for line in stanza.split("\0") if " " in line)
        if "worktree" in fields and "bare" not in stanza.split("\0"):
            branch = fields.get("branch")
            entries.append(
                (
                    fields["worktree"],
                    fields.get("HEAD", ""),
                    branch.removeprefix("refs/heads/") if branch else None,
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


type Merge = tuple[str, str, int]


def _integration(
    path: Path, main: str
) -> tuple[list[tuple[str, int]], dict[str, Merge], dict[str, Merge]]:
    history = []
    named = {}
    by_head = {}
    if main:
        for line in git(
            path,
            "log",
            "--first-parent",
            "--reverse",
            "--format=%H%x00%ct%x00%P%x00%s",
            main,
        ).splitlines():
            sha, seconds, parents, subject = line.split("\0", 3)
            at = int(seconds) * 1000
            history.append((sha, at))
            if len(shas := parents.split()) == 2:
                integration = (shas[0], shas[1], at)
                by_head.setdefault(shas[1], integration)
                match = re.match(
                    r"Merge (?:remote-tracking )?branch '([^']+)'|Merge pull request #\d+ from \S+?/(\S+)$",
                    subject,
                )
                if match:
                    name = match[1] or match[2]
                    named[name] = integration
    return history, named, by_head


def _contains(path: Path, ancestor: str, descendant: str) -> bool:
    return git(path, "merge-base", ancestor, descendant, required=False) == ancestor


def _lane_history(
    path: Path,
    lane: Lane,
    main: str,
    history: list[tuple[str, int]],
    merge: Merge | None,
    *,
    branch_exists: bool,
) -> None:
    if branch_exists and lane.branch and lane.created_at_ms is None:
        base, created = _branch_creation(path, lane.branch)
        lane.base_sha = base or lane.base_sha
        lane.created_at_ms = created
    if merge and lane.head_sha in (None, merge[1]):
        parent, lane.head_sha, lane.merged_at_ms = merge
        if not lane.base_sha:
            lane.base_sha = (
                git(path, "merge-base", parent, lane.head_sha, required=False) or None
            )
    if not lane.head_sha or not main:
        return
    if not lane.base_sha:
        base = git(path, "merge-base", main, lane.head_sha, required=False)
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
    if _contains(path, head, main):
        index = bisect_left(
            history, True, key=lambda row: _contains(path, head, row[0])
        )
        lane.merged_at_ms = (
            history[index][1] if index < len(history) else lane.merged_at_ms
        )
    else:
        lane.merged_at_ms = None


def _branch_lanes(
    store: Store,
    path: Path,
    main: str,
    main_branch: str,
    refs: str,
    worktrees: list[tuple[str, str, str | None]],
    root: str | None,
) -> None:
    previous = {
        row["lane_id"]: Lane(**dict(row))
        for row in store.db.execute(
            "SELECT * FROM git_branch_lanes WHERE repo_key=?", (store.source_id,)
        )
    }
    branches = {
        ref.removeprefix("refs/heads/"): sha
        for sha, ref in (line.split(" ", 1) for line in refs.splitlines())
        if ref.startswith("refs/heads/")
    }
    branches.update(
        {branch: sha for _, sha, branch in worktrees if branch and sha.strip("0")}
    )
    locations = [
        (workspace_hash(directory), sha, branch) for directory, sha, branch in worktrees
    ]
    attached = {branch: location for location, _, branch in locations if branch}
    live_paths = {location for location, _, _ in locations}
    threads = _lane_threads(store, root)
    creations, deletions, removals = _lane_events(store, root)
    history, merges, merged_heads = _integration(path, main)
    lanes: dict[str, tuple[str | None, str | None, str | None]] = {
        digest(["branch", name]): (name, branches.get(name), attached.get(name))
        for name in branches.keys()
        | threads.keys()
        | merges.keys()
        | creations.keys()
        | deletions.keys()
    }
    lanes.update(
        {
            digest(["worktree", location]): (None, sha, location)
            for location, sha, name in locations
            if not name and location
        }
    )
    named_heads = set(branches.values()) | {merge[1] for merge in merges.values()}
    named_heads.update(
        head for lane in previous.values() if lane.branch and (head := lane.head_sha)
    )
    anonymous_merges = {}
    for head, merge in merged_heads.items():
        lane_id = digest(["merged_head", head])
        if head in named_heads:
            if previous.pop(lane_id, None):
                store.db.execute(
                    "DELETE FROM git_branch_lanes WHERE repo_key=? AND lane_id=?",
                    (store.source_id, lane_id),
                )
        else:
            lanes[lane_id] = (None, head, None)
            anonymous_merges[lane_id] = merge
    known_paths = live_paths | {lane.worktree_path_hash for lane in previous.values()}
    known_paths.update(location for _, location in creations.values())
    for location in removals.keys() - known_paths:
        lanes[digest(["worktree", location])] = (None, None, location)
    for lane_id in sorted(lanes.keys() | previous.keys()):
        saved = previous.get(lane_id)
        name, head, location = lanes.get(
            lane_id, (saved.branch if saved else None, None, None)
        )
        lane = saved or Lane(store.source_id, lane_id, name)
        if head and head != lane.head_sha:
            lane.head_sha, lane.merged_at_ms = head, None
        observed_start, observed_path = creations.get(name or "", (None, None))
        lane.worktree_path_hash = location or observed_path or lane.worktree_path_hash
        if name in threads:
            lane.thread_id, lane.is_read_only = threads[name]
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
        store.db.execute(
            """INSERT OR REPLACE INTO git_branch_lanes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            astuple(lane),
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
    output = git(
        path,
        "log",
        "--format=%H%x00%ct%x00%P%x00%s",
        "--stdin",
        stdin="\n".join(revisions),
    )
    for line in output.split("\n") if output else ():
        sha, seconds, parents, subject = line.split("\0", 3)
        at = int(seconds) * 1000
        if store.includes(at):
            _commit(
                store,
                path,
                sha,
                at,
                branch,
                subject.startswith('Revert "'),
                root,
                merge=len(parents.split()) > 1,
            )


def _numstat(path: Path, sha: str) -> list[tuple[str, str, int | None, int | None]]:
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
    fields = iter(output.rstrip("\0").split("\0")) if output else iter(())
    changed = []
    for field in fields:
        added, deleted, name = field.split("\t", 2)
        if (
            not name
        ):  # NUL-delimited rename: discard the source and use the destination.
            next(fields)
            name = next(fields)
        rel_path = normalize_rel_path(name)
        changed.append(
            (
                rel_path,
                classify_file(rel_path),
                int(added) if added.isdecimal() else None,
                int(deleted) if deleted.isdecimal() else None,
            )
        )
    return changed


def _commit(
    store: Store,
    path: Path,
    sha: str,
    at: int,
    branch: str | None,
    revert: bool,
    root: str | None,
    *,
    merge: bool,
) -> None:
    changed = [] if merge else _numstat(path, sha)
    totals = (
        (None,) * 6
        if merge
        else tuple(
            sum(
                (entry[index] or 0)
                for entry in changed
                if kind is None or entry[1] == kind
            )
            for kind in (None, "prod", "test")
            for index in (2, 3)
        )
    )
    store.db.execute(
        """INSERT INTO git_commits (
             repo_key, commit_sha, branch, committed_at_ms, is_mainline, is_revert,
             files_changed, insertions, deletions, prod_insertions, prod_deletions,
             test_insertions, test_deletions, repo_root_hash
           ) VALUES (?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(repo_key, commit_sha) DO UPDATE SET
             files_changed=excluded.files_changed, insertions=excluded.insertions,
             deletions=excluded.deletions, prod_insertions=excluded.prod_insertions,
             prod_deletions=excluded.prod_deletions, test_insertions=excluded.test_insertions,
             test_deletions=excluded.test_deletions, repo_root_hash=excluded.repo_root_hash""",
        (
            store.source_id,
            sha,
            branch,
            at,
            revert,
            None if merge else len(changed),
            *totals,
            root,
        ),
    )
    if merge:
        store.db.execute(
            "DELETE FROM git_commit_files WHERE repo_key=? AND commit_sha=?",
            (store.source_id, sha),
        )
        return
    store.db.executemany(
        """INSERT INTO git_commit_files VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(repo_key, commit_sha, rel_path) DO UPDATE SET
             file_class=excluded.file_class, insertions=excluded.insertions,
             deletions=excluded.deletions""",
        ((store.source_id, sha, *entry) for entry in changed),
    )
