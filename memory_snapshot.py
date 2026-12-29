#!/usr/bin/env python3
"""Is a shared memory checkout exactly an approved Git commit?

Standalone preflight, from a source tree or an installed engine:

    python scripts/check_memory_snapshot.py --root MEMORY --commit FULL_ID --require-rule RULE_ID
    python -m memory_snapshot --root MEMORY --commit FULL_ID --require-rule RULE_ID

`memobank serve --federation` runs the same check at startup when the consumer
registry carries `memory_snapshot`, and then serves the verified rules from
memory for the rest of the session.

The served root (`server/`) and the trunk registry are read from disk and
compared with the commit's blob ids. Git's status is not trusted for this: it
hides ignored files and edits to assume-unchanged or skip-worktree files. The
bytes that matched are then validated and loaded from a private copy, so the
rules a session holds are the ones that were compared, whatever happens to the
checkout meanwhile. Each required rule must be an active, indexed spec or state
document of the served corpus that has not passed its `valid_until` date. Any
check that cannot run is a refusal.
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
import tempfile
from datetime import date
from pathlib import Path

import doc_validator
import memo_bank
import spec_sources
from project_config import COMMIT_ID, ProjectConfig, parse_registry

SERVED = "server"
TRUNK = "@island"
REGISTRY = doc_validator.REGISTRY_FILE
FILE_MODES = {"100644", "100755"}


class SnapshotError(Exception):
    """The checkout is not the approved snapshot, or that could not be shown."""


def _run_git(root: Path, *args: str) -> subprocess.CompletedProcess:
    # Inherited GIT_* variables could point Git at another repository or index.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0")
    try:
        # stdin is closed: the MCP server's own stdin carries the client's requests.
        return subprocess.run(["git", "-C", str(root), "-c", "core.fsmonitor=false", *args],
                              capture_output=True, env=env, stdin=subprocess.DEVNULL)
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


def _inspect(root: Path, expected_commit: str) -> tuple[str, dict[str, bytes]]:
    """Compare revision, index and served files with the commit.

    Returns their digest and the bytes that matched, by path."""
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
    return digest.hexdigest(), found


def _required(rule_ids) -> tuple[str, ...]:
    if isinstance(rule_ids, (str, bytes)):
        raise SnapshotError(f"required rule ids must be a list of ids: {rule_ids!r}")
    required = tuple(rule_ids)
    for rule_id in required:
        if not isinstance(rule_id, str) or not rule_id.strip():
            raise SnapshotError(f"invalid required rule id: {rule_id!r}")
    return required


def _not_governing(doc: memo_bank.CorpusDoc | None) -> str | None:
    """Why a required rule would not reach a reader as a rule, if it would not."""
    if doc is None:
        return "missing"
    if doc.kind not in memo_bank.DOC_KINDS_LIVE:
        return f"kind {doc.kind}"
    if doc.status != "active":
        return f"status {doc.status}"
    if not doc.indexed:
        return "not indexed"
    if memo_bank.is_expired(doc, date.today()):  # also a date that cannot be read
        return f"expired, valid_until {doc.valid_until}"
    return None if memo_bank.is_governing(doc) else "not governing"


def _validate(root: Path, required: tuple[str, ...] = ()) -> memo_bank.Corpus:
    """Validate the served corpus as the trunk registry scopes it; return it loaded.

    `root` is the private copy of the compared bytes, laid out like the checkout."""
    served, registry = root / SERVED, root / REGISTRY
    if not any(r.name == TRUNK and r.root == served for r in parse_registry(registry)):
        raise SnapshotError(f"trunk registry does not set rules_root to {SERVED}")
    # A registered source could name a file that was not compared with the commit.
    artifacts = set(spec_sources.artifact_paths(served))
    for path in artifacts:
        if not path.resolve().is_relative_to(served):
            raise SnapshotError(f"term source outside the served root: {path}")
    report = io.StringIO()
    # Nothing may reach stdout: under `serve` it is the MCP channel.
    with contextlib.redirect_stderr(report), contextlib.redirect_stdout(report):
        status = doc_validator.main([str(served), "--registry", str(registry), "--quiet"])
    if status:
        raise SnapshotError(f"{SERVED}/ failed validation:\n{report.getvalue().strip()}")
    # Load it as the server does: what it cannot load, no reader would get.
    # Only the served root is loaded, so a consumer's rule with the same id
    # cannot stand in for a required one.
    corpus = memo_bank.load_corpus([(TRUNK, served)])
    # It drops a file without recognisable frontmatter in silence, and so does the
    # validator. Spec-source documents may have none; any other one is a lost rule.
    loaded = {doc.abs_path for doc in corpus.docs()}
    lost = [path.relative_to(root).as_posix() for path in memo_bank._markdown_paths(served)
            if path not in loaded and path not in artifacts]
    if lost:
        raise SnapshotError(f"the server cannot load: {', '.join(lost)}")
    if not any(memo_bank.is_governing(doc) for doc in corpus.docs()):
        raise SnapshotError(f"no active rule under {SERVED}/docs")
    refused = [f"{rule_id} ({reason})" for rule_id in required
               if (reason := _not_governing(corpus.by_id.get(rule_id)))]
    if refused:
        raise SnapshotError(
            f"required rule not active under {SERVED}/docs: {', '.join(refused)}")
    return corpus


def _load_compared(root: Path, found: dict[str, bytes],
                   required: tuple[str, ...]) -> memo_bank.Corpus:
    """Validate and load the compared bytes, then name the checkout as their source.

    Reading the checkout again here would trust bytes that nothing compared: a
    file edited and restored while the check runs is clean before and after it.
    """
    with tempfile.TemporaryDirectory(prefix="memobank-snapshot-") as scratch:
        # Same directory name, so a registry path through the parent still resolves.
        copy = Path(scratch).resolve() / root.name
        for rel, data in found.items():
            target = copy / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        try:
            corpus = _validate(copy, required)
        except SnapshotError as exc:
            raise SnapshotError(str(exc).replace(str(copy), str(root))) from None
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}".replace(str(copy), str(root))
            raise SnapshotError(f"check could not run: {reason}") from None
    if not isinstance(corpus, memo_bank.Corpus):
        raise SnapshotError("check could not run: no corpus was loaded")
    served = root / SERVED
    corpus.corpora = {TRUNK: served}
    corpus.signatures = {}  # of the copy; a held corpus is never compared with disk
    for doc in corpus.docs():
        doc.corpus_root = served
    return corpus


def _verify(root: Path, expected_commit: str, required_rule_ids
            ) -> tuple[dict[str, str], memo_bank.Corpus]:
    """The check's result and the corpus loaded from the bytes that were compared."""
    if not isinstance(expected_commit, str) or not COMMIT_ID.fullmatch(expected_commit):
        raise SnapshotError(f"expected commit must be a full commit id: {expected_commit!r}")
    required = _required(required_rule_ids)
    try:
        root = Path(root).resolve()
        digest, found = _inspect(root, expected_commit)
        corpus = _load_compared(root, found, required)
        if _inspect(root, expected_commit)[0] != digest:
            raise SnapshotError("content changed during the check")
    except SnapshotError:
        raise
    except Exception as exc:  # whatever stops the check is a refusal, never a pass
        raise SnapshotError(f"check could not run: {type(exc).__name__}: {exc}") from exc
    return {"memory_commit": expected_commit, "content_digest": digest}, corpus


def check_snapshot(root: Path, expected_commit: str,
                   required_rule_ids=()) -> dict[str, str]:
    """Return the commit and content digest, or raise SnapshotError with the reason.

    Every id in `required_rule_ids` must be an active, indexed spec or state
    document under `server/docs` that has not passed its `valid_until` date.
    Without any, one active rule of any id passes.
    """
    return _verify(root, expected_commit, required_rule_ids)[0]


def verified_shared_corpus(config: ProjectConfig) -> tuple[dict[str, str], memo_bank.Corpus]:
    """Verify the checkout behind a consumer's pinned `rules_root`.

    Returns the check's result and the shared corpus, loaded from the bytes that
    were compared with the commit.
    The caller serves that object and never reloads it, so a later change to the
    checkout cannot reach a reader of the session.
    """
    pin = config.memory_snapshot
    if pin is None:
        raise SnapshotError(f"{config.registry_path} has no memory_snapshot")
    served = next((r.root for r in config.slices if r.name == TRUNK), None)
    if served is None:
        raise SnapshotError("memory_snapshot is set but rules_root is not")
    # rules_root is already resolved, so a link to another directory shows here.
    if served.name != SERVED:
        raise SnapshotError(
            f"rules_root must be the {SERVED}/ directory of the shared checkout: {served}")
    result, corpus = _verify(served.parent, pin.commit, pin.required_rule_ids)
    if corpus.corpora != {TRUNK: served}:
        raise SnapshotError(f"verified root is not rules_root: {served}")
    return result, corpus


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path,
                        help="top of the shared memory checkout")
    parser.add_argument("--commit", required=True, help="full id of the approved commit")
    parser.add_argument("--require-rule", action="append", default=[], metavar="ID",
                        help="id of a rule that must be active in the snapshot; repeat "
                             "for each one (without any, one active rule of any id passes)")
    args = parser.parse_args(argv)
    try:
        result = check_snapshot(args.root, args.commit, args.require_rule)
    except SnapshotError as exc:
        print(f"snapshot refused: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
