import hashlib
from pathlib import Path

from ._config import Artifact
from ._git import git
from ._store import Store
from ._values import Record, digest, now_ms, populated


def _describe(artifact_id: str, artifact: Artifact, overlay: Path) -> Record:
    path = artifact.path
    with path.open("rb") as stream:
        sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    git_sha = git(
        path.parent, "log", "-1", "--format=%H", "--", path.name, required=False
    )
    return populated(
        {
            "id": artifact_id,
            "kind": artifact.kind,
            "path": str(
                path.relative_to(overlay) if path.is_relative_to(overlay) else path
            ),
            "sha256": sha256,
            "gitSha": git_sha or None,
            "name": artifact.name,
            "harness": artifact.harness,
        }
    )


def collect(
    store: Store, artifacts: dict[str, Artifact], overlay: Path, previous: Record
) -> Record:
    entries = [
        _describe(key, artifact, overlay) for key, artifact in sorted(artifacts.items())
    ]
    cursor = {"digest": digest(entries)}
    if cursor != previous:
        at = now_ms()
        if store.includes(at):
            manifest_id = digest([store.source_id, cursor])
            store.manifest(
                {
                    "schemaVersion": 1,
                    "id": manifest_id,
                    "capturedAtMs": at,
                    "artifacts": entries,
                }
            )
    return cursor
