import os
import subprocess
from pathlib import Path

from ._extract import classify_file, normalize_rel_path
from ._store import Store
from ._values import Record, array, string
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
    tips = sorted(
        {entry.split(" ", 1)[0] for entry in refs.splitlines()} | ({head, main} - {""})
    )
    cursor = {"tips": tips, "main": main}
    if cursor == previous:
        return cursor
    excluded = [f"^{tip}" for tip in _known_tips(path, previous)]
    root = (
        workspace_hash(
            git(path, "rev-parse", "--show-toplevel", required=False) or str(path)
        )
        if tips
        else None
    )
    if head and branch:
        _new_commits(store, path, [head, *excluded], branch, root)
        excluded.append(f"^{head}")
    if tips:
        _new_commits(store, path, [*tips, *excluded], None, root)
    _mainline_changes(store, path, string(previous.get("main")) or "", main)
    return cursor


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
