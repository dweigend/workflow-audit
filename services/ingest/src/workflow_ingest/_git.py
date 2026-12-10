import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from ._extract import classify_file, normalize_rel_path
from ._store import Store, replace_columns, upsert
from ._values import Record, encode, now_ms, string, strings
from ._workspace import repo_key, workspace_hash

_COMMIT_FORMAT = "--format=%H%x00%ct%x00%P%x00%s"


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
    candidates = (configured,)
    if not configured:
        remote = git(
            path, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", required=False
        )
        candidates = (remote, "refs/heads/main", "refs/heads/master")
    for candidate in filter(None, candidates):
        if sha := git(
            path,
            "rev-parse",
            "--verify",
            "--end-of-options",
            f"{candidate}^{{commit}}",
            required=bool(configured),
        ):
            return sha
    return ""


def _known_tips(path: Path, previous: Record) -> list[str]:
    tips = strings(previous.get("tips"))
    return [
        tip
        for tip in tips
        if tip and git(path, "cat-file", "-t", tip, required=False) == "commit"
    ]


def _mainline_changes(store: Store, path: Path, previous: str, main: str) -> None:
    if main and previous == main:
        return
    if (
        main
        and previous
        and git(path, "cat-file", "-t", previous, required=False) == "commit"
    ):
        changes = git(
            path, "rev-list", "--left-right", f"{previous}...{main}"
        ).splitlines()
        updates = (
            (int(change.startswith(">")), store.source_id, change[1:])
            for change in changes
        )
    else:
        store.db.execute(
            "UPDATE git_commits SET is_mainline=0 WHERE repo_key=? AND is_mainline=1",
            (store.source_id,),
        )
        shas = git(path, "rev-list", main).splitlines() if main else ()
        updates = ((1, store.source_id, sha) for sha in shas)
    store.db.executemany(
        "UPDATE git_commits SET is_mainline=? WHERE repo_key=? AND commit_sha=?",
        updates,
    )


def collect(
    store: Store, path: Path, configured_mainline: str | None, previous: Record
) -> Record:
    branch = git(path, "symbolic-ref", "--quiet", "--short", "HEAD", required=False)
    head = git(path, "rev-parse", "--verify", "HEAD^{commit}", required=False)
    main = _mainline(path, configured_mainline)
    refs = git(
        path, "for-each-ref", "--format=%(objectname)", "refs/heads", "refs/remotes"
    )
    worktrees = _worktrees(path)
    candidates = {head, main, *refs.splitlines(), *(item.head for item in worktrees)}
    tips = sorted(tip for tip in candidates if tip.strip("0"))
    root = worktrees[0].location if worktrees else None
    _record_worktrees(store, path, worktrees)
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
            branch = fields.get("branch", "").removeprefix("refs/heads/") or None
            entries.append(
                Worktree(
                    workspace_hash(fields["worktree"]), fields.get("HEAD", ""), branch
                )
            )
    return entries


def _record_worktrees(store: Store, path: Path, worktrees: list[Worktree]) -> None:
    key = repo_key(str(path))
    if key is None:
        raise ValueError(f"Could not identify Git repository at {path}")
    at = now_ms()
    heads = {item.head for item in worktrees if item.head and item.head.strip("0")}
    output = git(path, "show", "-s", "--format=%H %ct", *sorted(heads)) if heads else ""
    dates = {
        sha: int(seconds) * 1000
        for sha, seconds in map(str.split, filter(None, output.splitlines()))
    }
    observed = {item.location: item for item in worktrees if item.location is not None}
    store.db.executemany(
        """INSERT INTO git_worktrees VALUES (?, ?, ?, ?, ?, NULL, ?)
           ON CONFLICT(repo_key,worktree_key) DO UPDATE SET branch=excluded.branch,
             last_seen_ms=excluded.last_seen_ms, removed_at_ms=NULL,
             last_commit_ms=excluded.last_commit_ms""",
        (
            (key, location, item.branch, at, at, dates.get(item.head))
            for location, item in observed.items()
        ),
    )
    store.db.execute(
        """UPDATE git_worktrees SET removed_at_ms=? WHERE repo_key=? AND removed_at_ms IS NULL
           AND worktree_key NOT IN (SELECT value FROM json_each(?))""",
        (at, key, encode(list(observed))),
    )


def _new_commits(
    store: Store, path: Path, revisions: list[str], branch: str | None, root: str | None
) -> None:
    output = git(path, "log", _COMMIT_FORMAT, "--stdin", stdin="\n".join(revisions))
    for line in output.split("\n") if output else ():
        sha, seconds, parents, subject = line.split("\0", 3)
        at = int(seconds) * 1000
        if store.includes(at):
            _commit(
                store, path, sha, at, subject, len(parents.split()) > 1, branch, root
            )


class FileChange(NamedTuple):
    rel_path: str
    file_class: str
    insertions: int | None
    deletions: int | None


def _numstat(path: Path, sha: str) -> list[FileChange]:
    output = git(
        path, "show", "--format=", "--numstat", "-z", "--find-renames", sha, "--"
    )
    fields = iter(output.rstrip("\0").split("\0") if output else ())
    changed = []
    for field in fields:
        added, deleted, name = field.split("\t", 2)
        if not name:  # NUL-delimited rename: keep the destination.
            next(fields)
            name = next(fields)
        rel_path = normalize_rel_path(name)
        insertions = int(added) if added.isdecimal() else None
        deletions = int(deleted) if deleted.isdecimal() else None
        changed.append(
            FileChange(rel_path, classify_file(rel_path), insertions, deletions)
        )
    return changed


def _commit(
    store: Store,
    path: Path,
    sha: str,
    at: int,
    subject: str,
    merge: bool,
    branch: str | None,
    root: str | None,
) -> None:
    changed = [] if merge else _numstat(path, sha)
    row: Record = {
        "repo_key": store.source_id,
        "commit_sha": sha,
        "branch": branch,
        "committed_at_ms": at,
        "is_revert": subject.startswith('Revert "'),
        "files_changed": None if merge else len(changed),
        "repo_root_hash": root,
    }
    for prefix, kind in (("", None), ("prod_", "prod"), ("test_", "test")):
        entries = [file for file in changed if kind is None or file.file_class == kind]
        counts = (None, None)
        if not merge:
            counts = (
                sum(file.insertions or 0 for file in entries),
                sum(file.deletions or 0 for file in entries),
            )
        row[prefix + "insertions"], row[prefix + "deletions"] = counts
    updates = replace_columns(
        row, "repo_key", "commit_sha", "branch", "committed_at_ms", "is_revert"
    )
    store.db.execute(upsert("git_commits", "repo_key, commit_sha", row, updates), row)
    store.db.execute(
        "DELETE FROM git_commit_files WHERE repo_key=? AND commit_sha=?",
        (store.source_id, sha),
    )
    store.db.executemany(
        "INSERT INTO git_commit_files VALUES (?, ?, ?, ?, ?, ?)",
        ((store.source_id, sha, *entry) for entry in changed),
    )
