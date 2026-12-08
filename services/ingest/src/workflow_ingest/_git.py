import os
import subprocess
from pathlib import Path

from ._store import Store
from ._values import Record, array, string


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
    return result.stdout.strip() if result.returncode == 0 else ""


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
    if head and branch:
        _new_commits(store, path, [head, *excluded], branch)
        excluded.append(f"^{head}")
    if tips:
        _new_commits(store, path, [*tips, *excluded], None)
    _mainline_changes(store, path, string(previous.get("main")) or "", main)
    return cursor


def _new_commits(
    store: Store, path: Path, revisions: list[str], branch: str | None
) -> None:
    output = git(
        path, "log", "--format=%H%x00%ct%x00%s", "--stdin", stdin="\n".join(revisions)
    )
    for line in output.split("\n") if output else ():
        sha, seconds, subject = line.split("\0", 2)
        at = int(seconds) * 1000
        if store.includes(at):
            store.db.execute(
                """INSERT OR IGNORE INTO git_commits
                   (repo_key, commit_sha, branch, committed_at_ms, is_mainline, is_revert)
                   VALUES (?, ?, ?, ?, 0, ?)""",
                (store.source_id, sha, branch, at, subject.startswith('Revert "')),
            )
