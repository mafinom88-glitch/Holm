from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from holm.forward_ledger import verify_ledger


def _run(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if check and result.returncode:
        raise RuntimeError(
            f"git {' '.join(args)} failed ({result.returncode}): "
            f"{result.stderr.strip()}"
        )
    return result


def _safe_relative_path(value: str) -> str:
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("storage paths must be safe repository-relative paths")
    return path.as_posix()


def create_ledger_manifest(
    ledger_path: Path,
    *,
    run_id: str,
    source_sha: str,
    observed_at: datetime,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create a reproducibility manifest bound to a verified ledger snapshot."""
    if not run_id or not source_sha:
        raise ValueError("run_id and source_sha are required")
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")
    payload = ledger_path.read_bytes() if ledger_path.exists() else b""
    state = verify_ledger(ledger_path)
    return {
        "schema_version": 1,
        "run_id": run_id,
        "source_sha": source_sha,
        "observed_at_utc": observed_at.astimezone(UTC).isoformat(),
        "ledger_sha256": hashlib.sha256(payload).hexdigest(),
        "ledger_head_hash": state["head_hash"],
        "event_count": state["events"],
        "metadata": metadata or {},
    }


def persist_ledger_to_git_branch(
    *,
    repository: Path,
    ledger_path: Path,
    manifest_path: Path,
    branch: str,
    ledger_destination: str = "ledger/events.jsonl",
    manifest_destination: str,
) -> dict[str, Any]:
    """Persist an append-only verified ledger and immutable run manifest to a Git branch.

    The caller must serialize writers (for example with one GitHub Actions
    concurrency group). Existing ledger bytes must be an exact prefix of the
    new snapshot; an existing run manifest can never be replaced.
    """
    ledger_destination = _safe_relative_path(ledger_destination)
    manifest_destination = _safe_relative_path(manifest_destination)
    if ledger_destination == manifest_destination:
        raise ValueError("ledger and manifest destinations must differ")
    branch_check = subprocess.run(
        ["git", "check-ref-format", "--branch", branch],
        capture_output=True,
        text=True,
        check=False,
    )
    if branch_check.returncode:
        raise ValueError("invalid Git storage branch")
    if not repository.is_dir() or not ledger_path.is_file() or not manifest_path.is_file():
        raise ValueError("repository, ledger, and manifest must exist")

    ledger_bytes = ledger_path.read_bytes()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    state = verify_ledger(ledger_path)
    if (
        manifest.get("ledger_sha256") != hashlib.sha256(ledger_bytes).hexdigest()
        or manifest.get("ledger_head_hash") != state["head_hash"]
        or manifest.get("event_count") != state["events"]
        or not manifest.get("run_id")
    ):
        raise ValueError("manifest does not match the verified ledger snapshot")

    root = Path(_run(repository, "rev-parse", "--show-toplevel").stdout.strip())
    _run(root, "fetch", "origin")
    remote = _run(
        root, "ls-remote", "--exit-code", "--heads", "origin",
        f"refs/heads/{branch}", check=False,
    )
    if remote.returncode not in {0, 2}:
        raise RuntimeError(f"unable to inspect remote storage branch: {remote.stderr.strip()}")

    if remote.returncode == 0:
        _run(
            root, "fetch", "origin",
            f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
        )

    with tempfile.TemporaryDirectory(prefix="holm-forward-ledger-") as temporary:
        worktree = Path(temporary) / "worktree"
        if remote.returncode == 0:
            _run(
                root, "worktree", "add", "--detach", str(worktree),
                f"refs/remotes/origin/{branch}",
            )
        else:
            _run(root, "worktree", "add", "--detach", str(worktree), "HEAD")
            _run(worktree, "checkout", "--orphan", branch)

        try:
            target_ledger = worktree / ledger_destination
            target_manifest = worktree / manifest_destination
            if target_ledger.exists():
                previous = target_ledger.read_bytes()
                if not ledger_bytes.startswith(previous):
                    raise ValueError("new ledger is not an append-only extension of stored history")
            if target_manifest.exists():
                if target_manifest.read_bytes() != manifest_path.read_bytes():
                    raise ValueError("run manifest is immutable and already exists")

            target_ledger.parent.mkdir(parents=True, exist_ok=True)
            target_manifest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ledger_path, target_ledger)
            shutil.copyfile(manifest_path, target_manifest)
            _run(worktree, "add", "--", ledger_destination, manifest_destination)
            changed = _run(worktree, "diff", "--cached", "--quiet", check=False)
            if changed.returncode == 0:
                return {"persisted": False, "reason": "already present", "branch": branch}
            if changed.returncode != 1:
                raise RuntimeError("unable to inspect staged Git storage changes")

            _run(
                worktree,
                "-c", "user.name=Holm Forward Validation",
                "-c", "user.email=holm-forward-validation@users.noreply.github.com",
                "commit", "-m", f"Persist forward ledger run {manifest['run_id']}",
            )
            _run(worktree, "push", "origin", f"HEAD:refs/heads/{branch}")
            commit = _run(worktree, "rev-parse", "HEAD").stdout.strip()
            return {"persisted": True, "branch": branch, "commit": commit}
        finally:
            _run(root, "worktree", "remove", "--force", str(worktree), check=False)
            _run(root, "worktree", "prune", check=False)

def restore_ledger_from_git_branch(
    *,
    repository: Path,
    ledger_path: Path,
    branch: str,
    ledger_destination: str = "ledger/events.jsonl",
) -> dict[str, Any]:
    """Restore durable ledger state without discarding a valid local append-only tail."""
    ledger_destination = _safe_relative_path(ledger_destination)
    branch_check = subprocess.run(
        ["git", "check-ref-format", "--branch", branch],
        capture_output=True,
        text=True,
        check=False,
    )
    if branch_check.returncode:
        raise ValueError("invalid Git storage branch")
    root = Path(_run(repository, "rev-parse", "--show-toplevel").stdout.strip())
    _run(root, "fetch", "origin")
    remote = _run(
        root, "ls-remote", "--exit-code", "--heads", "origin",
        f"refs/heads/{branch}", check=False,
    )
    if remote.returncode == 2:
        return {"restored": False, "reason": "storage branch does not exist", "events": 0}
    if remote.returncode != 0:
        raise RuntimeError(f"unable to inspect remote storage branch: {remote.stderr.strip()}")
    _run(
        root, "fetch", "origin",
        f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
    )
    ref = f"refs/remotes/origin/{branch}"
    exists = _run(root, "cat-file", "-e", f"{ref}:{ledger_destination}", check=False)
    if exists.returncode == 0:
        result = subprocess.run(
            ["git", "-C", str(root), "show", f"{ref}:{ledger_destination}"],
            capture_output=True,
            check=False,
        )
        if result.returncode:
            raise RuntimeError("unable to read remote forward ledger")
        remote_bytes = result.stdout
    else:
        remote_bytes = b""

    local_bytes = ledger_path.read_bytes() if ledger_path.exists() else b""
    if local_bytes:
        verify_ledger(ledger_path)
    if remote_bytes:
        with tempfile.TemporaryDirectory(prefix="holm-ledger-verify-") as temporary:
            remote_copy = Path(temporary) / "events.jsonl"
            remote_copy.write_bytes(remote_bytes)
            remote_state = verify_ledger(remote_copy)
    else:
        remote_state = {"events": 0, "head_hash": "0" * 64, "event_ids": set()}

    if local_bytes and remote_bytes:
        if local_bytes.startswith(remote_bytes):
            return {
                "restored": False,
                "reason": "local ledger contains an unpushed append-only tail",
                "events": verify_ledger(ledger_path)["events"],
            }
        if not remote_bytes.startswith(local_bytes):
            raise ValueError("local and remote ledgers have divergent histories")
    elif local_bytes and not remote_bytes:
        return {
            "restored": False,
            "reason": "local ledger exists before remote ledger initialization",
            "events": verify_ledger(ledger_path)["events"],
        }

    if remote_bytes and remote_bytes != local_bytes:
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=ledger_path.parent, prefix=f".{ledger_path.name}.",
                delete=False,
            ) as handle:
                temporary_path = handle.name
                handle.write(remote_bytes)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, ledger_path)
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)
        return {"restored": True, "events": remote_state["events"]}
    return {
        "restored": False,
        "reason": "local ledger already matches remote",
        "events": remote_state["events"],
    }

def read_json_from_git_branch(
    *,
    repository: Path,
    branch: str,
    destination: str,
) -> dict[str, Any] | None:
    """Read an immutable JSON manifest from the durable data branch."""
    destination = _safe_relative_path(destination)
    branch_check = subprocess.run(
        ["git", "check-ref-format", "--branch", branch],
        capture_output=True,
        text=True,
        check=False,
    )
    if branch_check.returncode:
        raise ValueError("invalid Git storage branch")
    root = Path(_run(repository, "rev-parse", "--show-toplevel").stdout.strip())
    _run(root, "fetch", "origin")
    remote = _run(
        root, "ls-remote", "--exit-code", "--heads", "origin",
        f"refs/heads/{branch}", check=False,
    )
    if remote.returncode == 2:
        return None
    if remote.returncode != 0:
        raise RuntimeError(f"unable to inspect remote storage branch: {remote.stderr.strip()}")
    _run(
        root, "fetch", "origin",
        f"+refs/heads/{branch}:refs/remotes/origin/{branch}",
    )
    ref = f"refs/remotes/origin/{branch}"
    exists = _run(root, "cat-file", "-e", f"{ref}:{destination}", check=False)
    if exists.returncode == 1:
        return None
    if exists.returncode != 0:
        raise RuntimeError(f"unable to inspect remote manifest: {exists.stderr.strip()}")
    result = subprocess.run(
        ["git", "-C", str(root), "show", f"{ref}:{destination}"],
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise RuntimeError("unable to read remote manifest")
    try:
        payload = json.loads(result.stdout)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("remote manifest is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("remote manifest must be a JSON object")
    return payload
