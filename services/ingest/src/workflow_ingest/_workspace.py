import subprocess
from functools import lru_cache
from pathlib import Path

from ._extract import text_hash


@lru_cache(maxsize=1024)
def workspace_hash(path: str) -> str | None:
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        return None
    return text_hash(candidate.resolve().as_posix())


@lru_cache(maxsize=1024)
def repo_key(workspace: str) -> str | None:
    """Hash the common Git directory shared by a checkout and its worktrees."""
    try:
        root = Path(workspace).expanduser()
        if not root.is_absolute():
            return None
        result = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            cwd=root,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            check=False,
        )
        if result.returncode == 0 and (common := result.stdout.rstrip("\n")):
            return workspace_hash(str(root / common))
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


@lru_cache(maxsize=1024)
def worktree_path(path: str) -> bool:
    candidate = Path(path)
    if not candidate.is_absolute():
        return False
    if {".worktrees", "worktrees"} & set(candidate.parts):
        return True
    for directory in (candidate, *candidate.parents):
        marker = directory / ".git"
        try:
            if marker.is_dir():
                return False
            if marker.is_file():
                return "/worktrees/" in marker.read_text(errors="replace")
        except OSError:
            return False
    return False
