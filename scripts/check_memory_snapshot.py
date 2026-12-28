#!/usr/bin/env python3
"""Local preflight: is a shared memory checkout exactly an approved Git commit?

Run it before a reader starts on the checkout:

    python scripts/check_memory_snapshot.py --root /path/to/memory --commit <full id>

The served root (`server/`) and the trunk registry are read from disk and
compared with the commit's blob ids. Git's status is not trusted for this: it
hides ignored files and edits to assume-unchanged or skip-worktree files. It is
a point-in-time check and cannot stop a later edit. Any check that cannot run
is a refusal.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

import doc_validator  # noqa: E402
import memo_bank  # noqa: E402
import spec_sources  # noqa: E402
from project_config import parse_registry  # noqa: E402

SERVED = "server"
REGISTRY = doc_validator.REGISTRY_FILE
FILE_MODES = {"100644", "100755"}


class SnapshotError(Exception):
    """The checkout is not the approved snapshot, or that could not be shown."""


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess:
    # Inherited GIT_* variables could point Git at another repository or index.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0")
    try:
        return subprocess.run(["git", "-C", str(root), "-c", "core.fsmonitor=false", *args],
                              capture_output=True, env=env)
    except FileNotFoundError as exc:
        raise SnapshotError("git is not available") from exc


def _git(root: Path, *args: str) -> bytes:
    done = _run_git(root, *args)
    if done.returncode:
        raise SnapshotError(f"git {args[0]} failed: {os.fsdecode(done.stderr).strip()}")
    return done.stdout


def _records(output: bytes) -> list[str]:
    return [os.fsdecode(r) for r in output.split(b"\0") if r]


def _check_revision(root: Path, expected_commit: str) -> None:
    top = _run_git(root, "rev-parse", "--show-toplevel")
    if top.returncode:
        raise SnapshotError(f"not a Git checkout: {root}: {os.fsdecode(top.stderr).strip()}")
    if Path(os.fsdecode(top.stdout).rstrip("\n")).resolve() != root:
        raise SnapshotError(f"not the top of a Git checkout: {root}")
    head = _git(root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    if head != expected_commit:
        raise SnapshotError(f"HEAD is {head}, expected {expected_commit}")
    staged = _records(_git(root, "diff-index", "--cached", "--no-renames",
                           "--name-only", "-z", expected_commit))
    if staged:
        raise SnapshotError(f"staged changes: {', '.join(staged)}")


def _committed_inputs(root: Path, commit: str) -> dict[str, str]:
    """Path -> blob id for everything the commit puts in front of a reader."""
    blobs = {}
    for record in _records(_git(root, "ls-tree", "-r", "-z", "--full-tree", commit)):
        header, path = record.split("\t", 1)
        mode, _kind, oid = header.split()
        if path not in (SERVED, REGISTRY) and not path.startswith(SERVED + "/"):
            continue
        if mode not in FILE_MODES:
            raise SnapshotError(f"committed symlink or submodule: {path}")
        blobs[path] = oid
    if REGISTRY not in blobs:
        raise SnapshotError(f"the commit has no trunk registry {REGISTRY}")
    # The server skips directories under docs/ whose names start with "_".
    if not any(p.startswith(f"{SERVED}/docs/") and p.endswith(".md")
               and not any(d.startswith("_") for d in p.split("/")[2:-1])
               for p in blobs):
        raise SnapshotError(f"empty corpus: no committed Markdown under {SERVED}/docs")
    return blobs


def _lstat(root: Path, rel: str) -> os.stat_result:
    try:
        info = (root / rel).lstat()
    except FileNotFoundError as exc:
        raise SnapshotError(f"committed file is missing: {rel}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise SnapshotError(f"symlink in the checkout: {rel}")
    return info


def _extra(root: Path, rel: str) -> SnapshotError:
    ignored = _run_git(root, "check-ignore", "-q", "--", rel)
    if ignored.returncode not in (0, 1):
        raise SnapshotError(f"git check-ignore failed: {os.fsdecode(ignored.stderr).strip()}")
    return SnapshotError(f"{'ignored' if ignored.returncode == 0 else 'untracked'} file: {rel}")


def _read_committed(root: Path, rel: str, oid: str) -> bytes:
    """The file's raw bytes, provided they hash to the committed blob id."""
    if not stat.S_ISREG(_lstat(root, rel).st_mode):
        raise SnapshotError(f"not a regular file: {rel}")
    data = (root / rel).read_bytes()
    algorithm = hashlib.sha1 if len(oid) == 40 else hashlib.sha256
    if algorithm(b"blob %d\0" % len(data) + data).hexdigest() != oid:
        raise SnapshotError(f"modified tracked file: {rel}")
    return data


def _walk(root: Path, rel: str, blobs: dict[str, str], folders: set[str],
          found: dict[str, bytes]) -> None:
    """Read every file under `rel`, refusing whatever the commit does not hold."""
    info = _lstat(root, rel)
    if stat.S_ISDIR(info.st_mode):
        for name in sorted(os.listdir(root / rel)):
            _walk(root, f"{rel}/{name}", blobs, folders, found)
        if rel not in folders:  # reached only when empty: a file inside is named first
            raise SnapshotError(f"directory not in the commit: {rel}")
    elif rel in blobs:
        found[rel] = _read_committed(root, rel, blobs[rel])
    else:
        raise _extra(root, rel)


def _inspect(root: Path, expected_commit: str) -> str:
    """Compare revision, index and served files with the commit; return their digest."""
    _check_revision(root, expected_commit)
    blobs = _committed_inputs(root, expected_commit)
    folders = {path.rsplit("/", depth)[0] for path in blobs
               for depth in range(1, path.count("/") + 1)}
    found = {REGISTRY: _read_committed(root, REGISTRY, blobs[REGISTRY])}
    _walk(root, SERVED, blobs, folders, found)
    for path in sorted(blobs.keys() - found.keys()):
        raise SnapshotError(f"committed file is missing: {path}")
    digest = hashlib.sha256()
    for path in sorted(found):
        digest.update(os.fsencode(path) + b"\0" + hashlib.sha256(found[path]).digest())
    return digest.hexdigest()


def _validate(root: Path) -> None:
    """Validate the served corpus as the trunk registry scopes it."""
    served, registry = root / SERVED, root / REGISTRY
    if not any(r.name == "@island" and r.root == served for r in parse_registry(registry)):
        raise SnapshotError(f"trunk registry does not set rules_root to {SERVED}")
    # A registered source could name a file that was not compared with the commit.
    artifacts = set(spec_sources.artifact_paths(served))
    for path in artifacts:
        if not path.resolve().is_relative_to(served):
            raise SnapshotError(f"term source outside the served root: {path}")
    report = io.StringIO()
    with contextlib.redirect_stderr(report):
        status = doc_validator.main([str(served), "--registry", str(registry), "--quiet"])
    if status:
        raise SnapshotError(f"{SERVED}/ failed validation:\n{report.getvalue().strip()}")
    # Load it as the server does: what it cannot load, no reader would get.
    corpus = memo_bank.load_corpus([("@island", served)])
    # It drops a file without recognisable frontmatter in silence, and so does the
    # validator. Spec-source documents may have none; any other one is a lost rule.
    loaded = {doc.abs_path for doc in corpus.docs()}
    lost = [path.relative_to(root).as_posix() for path in memo_bank._markdown_paths(served)
            if path not in loaded and path not in artifacts]
    if lost:
        raise SnapshotError(f"the server cannot load: {', '.join(lost)}")
    if not any(memo_bank.is_governing(doc) for doc in corpus.docs()):
        raise SnapshotError(f"no active rule under {SERVED}/docs")


def check_snapshot(root: Path, expected_commit: str) -> dict[str, str]:
    """Return the commit and content digest, or raise SnapshotError with the reason."""
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", expected_commit):
        raise SnapshotError(f"expected commit must be a full commit id: {expected_commit!r}")
    try:
        root = Path(root).resolve()
        digest = _inspect(root, expected_commit)
        _validate(root)
        if _inspect(root, expected_commit) != digest:
            raise SnapshotError("content changed during the check")
    except SnapshotError:
        raise
    except Exception as exc:  # whatever stops the check is a refusal, never a pass
        raise SnapshotError(f"check could not run: {type(exc).__name__}: {exc}") from exc
    return {"memory_commit": expected_commit, "content_digest": digest}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path,
                        help="top of the shared memory checkout")
    parser.add_argument("--commit", required=True, help="full id of the approved commit")
    args = parser.parse_args(argv)
    try:
        result = check_snapshot(args.root, args.commit)
    except SnapshotError as exc:
        print(f"snapshot refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
