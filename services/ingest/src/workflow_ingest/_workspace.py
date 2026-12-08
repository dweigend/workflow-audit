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
