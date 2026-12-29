"""Frontmatter validator for a memo-bank docs corpus.

Implements docs/specs/schema-frontmatter-v1.md against docs/**/*.md.
Haft's own carriers (.haft/specs/*.md) use a different fenced format and
are validated by `haft spec check`; this validator delegates them by
default but reads their frontmatter so cross-references can resolve.

Failure mode is always exit-non-zero. No --warn-only flag. Per the V2
decision's invariant: the validator's failure mode is always "fail the
build", never "warn".
"""

from __future__ import annotations

import argparse
import io
import os
import subprocess
import tempfile
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

import frontmatter
import yaml

from project_config import SliceRef, owner

KINDS = {"spec", "state", "archive", "term", "note", "prob", "dec"}
LIVE_KINDS = {"spec", "state"}
STATUS_BY_KIND = {
    "spec": {"draft", "active", "superseded", "deprecated"},
    "state": {"draft", "active", "superseded", "deprecated"},
    "archive": {"landed", "superseded", "abandoned"},
    "term": {"draft", "active", "deprecated"},
}
SLUG_RE = re.compile(r"^[a-z][a-z0-9-]*$|^[A-Z]{2,4}\.[a-z][a-z0-9-]*\.\d+$")
REF_RE = re.compile(r"^(spec|state|archive|term|note|prob|dec):[A-Za-z0-9._-]+$")
REQUIRED_COMMON = ["id", "kind", "subproject", "title", "owner",
                   "status", "last_reviewed", "applies_to", "tags",
                   "related", "indexed"]
REQUIRED_ARCHIVE = ["feature", "date", "produced", "superseded_by"]
# The subproject enum is the island's slice names (see load_subprojects); this
# default applies only to a corpus with no .island-slices.json above it.
SUBPROJECTS = {"umbrella", "server", "frontend", "game-app"}
REGISTRY_FILE = ".island-slices.json"


@dataclass
class Issue:
    level: str  # "error" or "warn"
    path: Path
    msg: str

    def __str__(self) -> str:
        tag = "ERROR" if self.level == "error" else "warn"
        return f"[{tag}] {self.path}: {self.msg}"


@dataclass
class Doc:
    path: Path
    meta: dict
    body: str

    @property
    def id(self) -> str | None:
        return self.meta.get("id")

    @property
    def kind(self) -> str | None:
        return self.meta.get("kind")


@dataclass
class Registry:
    by_kind_id: dict[tuple[str, str], Doc] = field(default_factory=dict)

    def add(self, doc: Doc) -> None:
        if doc.kind and doc.id:
            self.by_kind_id[(doc.kind, doc.id)] = doc

    def resolves(self, ref: str) -> bool:
        if ":" not in ref:
            return False
        kind, doc_id = ref.split(":", 1)
        return (kind, doc_id) in self.by_kind_id


def find_island_registry(start: Path) -> Path | None:
    """The nearest .island-slices.json at or above `start`, or None.

    Nested sub-repos are crossed on purpose: a slice root may be its own git
    repo inside the island, as the pre-commit hook's own island lookup assumes.
    """
    for d in (start, *start.parents):
        if (d / REGISTRY_FILE).is_file():
            return d / REGISTRY_FILE
    return None


def load_subprojects(corpus_root: Path) -> set[str]:
    """The island's declared subproject enum: one value per registry slice.

    `corpus_root` may be the island root or a slice root nested under it, so
    the registry is the nearest one at or above it. None found -> SUBPROJECTS.
    """
    registry = find_island_registry(corpus_root)
    if registry is None:
        return set(SUBPROJECTS)
    from project_config import parse_registry
    return validation_scope(corpus_root, parse_registry(registry))[0]


def validation_scope(root, refs):
    """Shared rules can target any consumer. Parent patterns can target children."""
    from project_config import lineage
    for ref in refs:
        if ref.shared and root == ref.root:
            return {ref.name}, None
    owners = {r.name for r in refs if r.root == root}
    children = [r.root for r in refs if not r.shared
                and owners.intersection(lineage(refs, r.name)[:-1])]
    return {r.name for r in refs if not r.shared}, [root, *children]


def parse_frontmatter_md(path: Path) -> Doc | None:
    """Parse a docs/**/*.md file with --- YAML frontmatter ---."""
    try:
        fm = frontmatter.load(path)
    except Exception as e:
        raise ValueError(f"frontmatter parse failure: {e}") from e
    if not fm.metadata:
        return None
    return Doc(path=path, meta=fm.metadata, body=fm.content)


def parse_haft_spec_md(path: Path) -> list[Doc]:
    """Parse .haft/specs/*.md files (haft's fenced ```yaml spec-section blocks)."""
    text = path.read_text()
    docs: list[Doc] = []
    for match in re.finditer(
        r"```yaml\s+spec-section\s*\n(.*?)\n```", text, re.DOTALL
    ):
        try:
            meta = yaml.safe_load(match.group(1)) or {}
        except yaml.YAMLError:
            continue
        if isinstance(meta, dict) and meta.get("id") and meta.get("kind"):
            docs.append(Doc(path=path, meta=meta, body=""))
    return docs


_HAFT_ID_RE = re.compile(r"^id:\s*(\S+)\s*$", re.MULTILINE)


def parse_haft_id_only(path: Path) -> Doc | None:
    """Lightweight haft-carrier id extraction.

    Haft's own writer doesn't always quote title strings, which makes them
    invalid YAML when the title contains a colon. We don't need the full
    frontmatter for haft carriers — only the `id` field for cross-ref
    resolution. Regex-extracting `id:` from the first --- block is robust
    against haft's title-quoting bug and matches haft's own slug format
    exactly.
    """
    try:
        text = path.read_text()
    except Exception:
        return None
    # Look only inside the first --- ... --- frontmatter block
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 4)
    if end < 0:
        return None
    block = text[:end]
    m = _HAFT_ID_RE.search(block)
    if not m:
        return None
    return Doc(path=path, meta={"id": m.group(1)}, body="")


HAFT_DIR_TO_KIND = {
    "notes": "note",
    "problems": "prob",
    "decisions": "dec",
    "solutions": "sol",
    "refresh": "ref",
}


def discover(root: Path) -> Iterable[tuple[Path, str, str | None]]:
    """Yield (path, source, kind_override) tuples.

    kind_override is the schema-native kind for haft carriers, derived from
    their parent directory. None for docs/ files (they declare their own
    kind in frontmatter).
    """
    for p in (root / "docs").rglob("*.md"):
        # Skip meta DIRECTORIES: any directory segment beginning with '_' (e.g.
        # docs/_templates/) holds authoring aids, not corpus documents. Only
        # directory segments count — a file like docs/specs/_schema-reference.md
        # is a real corpus doc (the leading underscore just sorts it first).
        rel = p.relative_to(root / "docs")
        if any(part.startswith("_") for part in rel.parts[:-1]):
            continue
        yield p, "docs", None
    haft = root / ".haft"
    if (haft / "specs").exists():
        for p in (haft / "specs").glob("*.md"):
            yield p, "haft-spec", "spec"
    for sub, kind in HAFT_DIR_TO_KIND.items():
        d = haft / sub
        if not d.exists():
            continue
        for p in d.glob("*.md"):
            yield p, "haft-simple", kind


def build_registry(root: Path) -> tuple[Registry, list[Issue]]:
    reg = Registry()
    issues: list[Issue] = []
    seen_ids: dict[tuple[str, str], Path] = {}
    for path, source, kind_override in discover(root):
        try:
            if source == "haft-spec":
                docs_in_file = parse_haft_spec_md(path)
            elif source == "haft-simple":
                # Lightweight extraction — haft carriers participate in the
                # cross-ref registry only, not in full schema validation.
                d = parse_haft_id_only(path)
                docs_in_file = [d] if d else []
            else:
                d = parse_frontmatter_md(path)
                docs_in_file = [d] if d else []
        except ValueError as e:
            issues.append(Issue("error", path, str(e)))
            continue
        for doc in docs_in_file:
            # For haft carriers, the schema-native kind comes from the
            # parent directory, NOT from the haft frontmatter (which uses
            # capitalized full names like "Note", "ProblemCard",
            # "DecisionRecord", "environment-change", etc.).
            if kind_override is not None:
                doc.meta = dict(doc.meta, kind=kind_override)
            kind = doc.kind
            doc_id = doc.id
            if kind and doc_id:
                key = (kind, doc_id)
                if key in seen_ids:
                    issues.append(Issue(
                        "error", path,
                        f"id '{doc_id}' (kind {kind}) duplicates "
                        f"earlier definition in {seen_ids[key]}",
                    ))
                seen_ids[key] = path
                reg.add(doc)
    return reg, issues


def _matches_consumer(root: Path, pattern: str, refs: list[SliceRef]) -> bool:
    # Before Python 3.13, a trailing ** alone yields directories only.
    if pattern.split("/")[-1] == "**":
        pattern += "/*"
    for path in root.glob(pattern):
        if not path.is_file():
            continue
        consumer = owner(refs, path)
        if consumer is None or consumer.root == root:
            return True
    return False


def validate_doc(doc: Doc, reg: Registry, corpus_root: Path | None = None,
                 subprojects: set[str] | None = None,
                 match_roots: list[Path] | None = None, shared: bool = False,
                 refs: list[SliceRef] | None = None) -> list[Issue]:
    """Schema-check one doc. `subprojects` is the allowed enum; None -> SUBPROJECTS."""
    issues: list[Issue] = []
    m = doc.meta

    # Required fields (common)
    for f in REQUIRED_COMMON:
        if f not in m:
            issues.append(Issue("error", doc.path,
                                f"missing required field '{f}'"))

    kind = m.get("kind")
    if kind not in KINDS:
        issues.append(Issue("error", doc.path,
                            f"kind '{kind}' not in {sorted(KINDS)}"))
        return issues  # downstream checks depend on kind

    # id slug
    if (i := m.get("id")) and not SLUG_RE.match(str(i)):
        issues.append(Issue("error", doc.path,
                            f"id '{i}' is not a valid slug "
                            f"(lowercase kebab-case or TS/ES dotted form)"))

    # status per kind
    status = m.get("status")
    allowed = STATUS_BY_KIND.get(kind, set())
    if status and status not in allowed:
        issues.append(Issue("error", doc.path,
                            f"status '{status}' not allowed for kind "
                            f"'{kind}'; allowed: {sorted(allowed)}"))

    # subproject
    sub = m.get("subproject")
    subs = SUBPROJECTS if subprojects is None else subprojects
    if sub and sub not in subs:
        issues.append(Issue("error", doc.path,
                            f"subproject '{sub}' not in {sorted(subs)}"))

    # indexed semantics
    indexed = m.get("indexed")
    if kind in LIVE_KINDS and indexed is False:
        issues.append(Issue("error", doc.path,
                            f"kind '{kind}' must have indexed: true"))
    if kind == "archive" and indexed is True:
        issues.append(Issue("error", doc.path,
                            "kind 'archive' must have indexed: false"))

    # archive-specific required fields
    if kind == "archive":
        for f in REQUIRED_ARCHIVE:
            if f not in m:
                issues.append(Issue("error", doc.path,
                                    f"archive entry missing required '{f}'"))

    # related: strict resolution
    for ref in m.get("related") or []:
        if not REF_RE.match(str(ref)):
            issues.append(Issue("error", doc.path,
                                f"related: '{ref}' has invalid format "
                                f"(expected '<kind>:<id>')"))
            continue
        if not reg.resolves(str(ref)):
            issues.append(Issue("error", doc.path,
                                f"related: '{ref}' does not resolve"))

    # applies_to reachability (skip for archive per the V2 constraint).
    # Per V2-nested architecture: applies_to globs are interpreted relative
    # to the CORPUS root passed via --root, NOT relative to the umbrella
    # (which may be a different repo entirely). When corpus_root is not
    # supplied, fall back to walking up to find a marker (.haft/ for the
    # umbrella case, otherwise the nearest docs/specs/ ancestor).
    if kind in LIVE_KINDS:
        if corpus_root is not None:
            root = corpus_root
        else:
            root = doc.path.resolve().parents[0]
            # Walk up to the project root. Markers are generic (a git repo, or the
            # memo-bank registry); `.haft/` is kept for projects that use it. Without
            # a generic marker the walk used to run past the project and resolve
            # applies_to against the home directory.
            markers = (".git", ".island-slices.json", ".haft")
            while root.parent != root:
                if any((root / m).exists() for m in markers):
                    break
                if (root / "docs" / "specs").is_dir() and root != doc.path.parent:
                    break
                root = root.parent
        for pattern in m.get("applies_to") or []:
            if (not isinstance(pattern, str) or not pattern or Path(pattern).is_absolute()
                    or ".." in Path(pattern).parts or "\\" in pattern
                    or any("**" in part and part != "**" for part in pattern.split("/"))):
                issues.append(Issue("error", doc.path, f"invalid applies_to glob: {pattern!r}"))
                continue
            if not shared and not any(_matches_consumer(r, pattern, refs or [])
                                      for r in match_roots or [root]):
                issues.append(Issue("error", doc.path,
                                    f"applies_to: '{pattern}' matches "
                                    f"zero files under {root}"))

    return issues


def _json_serializable(value):
    """Coerce non-JSON-native types (e.g. dates) to strings."""
    if isinstance(value, (str, int, float, bool, type(None))):
        return value
    if isinstance(value, list):
        return [_json_serializable(v) for v in value]
    if isinstance(value, dict):
        return {k: _json_serializable(v) for k, v in value.items()}
    return str(value)  # datetime, etc.


def build_index(root: Path, reg: Registry) -> dict:
    """Build a deterministic, JSON-serializable index of the corpus.

    The MCP memo-bank service reads this at startup (regenerable from
    frontmatter via `validator.py --index <path>`). Source of truth stays
    in the markdown files; the index is a cache.
    """
    docs_entries: list[dict] = []
    haft_entries: list[dict] = []

    for path, source, kind_override in discover(root):
        if source == "docs":
            try:
                doc = parse_frontmatter_md(path)
            except ValueError:
                continue
            if doc is None:
                continue
            m = doc.meta
            docs_entries.append({
                "id": m.get("id"),
                "kind": m.get("kind"),
                "subproject": m.get("subproject"),
                "title": m.get("title"),
                "status": m.get("status"),
                "owner": m.get("owner"),
                "path": str(path.relative_to(root)),
                "applies_to": _json_serializable(m.get("applies_to") or []),
                "tags": _json_serializable(m.get("tags") or []),
                "related": _json_serializable(m.get("related") or []),
                "indexed": m.get("indexed"),
                "last_reviewed": _json_serializable(m.get("last_reviewed")),
                "valid_until": _json_serializable(m.get("valid_until")),
            })
        elif source == "haft-spec":
            for doc in parse_haft_spec_md(path):
                haft_entries.append({
                    "kind": "spec",
                    "id": doc.id,
                    "title": doc.meta.get("title"),
                    "status": doc.meta.get("status"),
                    "path": str(path.relative_to(root)),
                })
        elif source == "haft-simple":
            d = parse_haft_id_only(path)
            if d and kind_override:
                haft_entries.append({
                    "kind": kind_override,
                    "id": d.id,
                    "path": str(path.relative_to(root)),
                })

    docs_entries.sort(key=lambda d: (d.get("kind") or "", d.get("id") or ""))
    haft_entries.sort(key=lambda d: (d.get("kind") or "", d.get("id") or ""))

    return {
        "version": 1,
        "schema": "schema-frontmatter-v1",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stats": {
            "docs_count": len(docs_entries),
            "haft_count": len(haft_entries),
            "registered": len(reg.by_kind_id),
        },
        "docs": docs_entries,
        "haft_carriers": haft_entries,
    }


def _git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-C", str(root), *args], input=data, check=True,
                          stdout=subprocess.PIPE).stdout


def _snapshot(root: Path, tree: Path) -> None:
    """Materialize regular staged paths. Only docs and registry need their bytes.

    Source globs only require a path. Avoid reading large unrelated source files,
    executing checkout filters or following staged symlinks out of the snapshot.
    """
    blobs = []
    for record in _git(root, "ls-files", "--stage", "-z").split(b"\0"):
        if not record:
            continue
        header, raw = record.split(b"\t", 1)
        mode, oid, stage = header.split()
        if stage != b"0":
            raise ValueError(f"unmerged path {os.fsdecode(raw)}")
        if mode not in (b"100644", b"100755"):
            continue
        rel = Path(os.fsdecode(raw))
        path = tree / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if rel.name == REGISTRY_FILE or (rel.suffix == ".md" and
                                          {"docs", ".haft"}.intersection(rel.parts)):
            blobs.append((oid, path))
        else:
            path.touch()
    if blobs:
        stream = io.BytesIO(_git(root, "cat-file", "--batch",
                                 data=b"".join(oid + b"\n" for oid, _ in blobs)))
        for _, path in blobs:
            size = int(stream.readline().split()[-1])
            path.write_bytes(stream.read(size))
            if stream.read(1) != b"\n":
                raise ValueError("incomplete Git snapshot")


def validate_staged(root: Path, registry: Path) -> int:
    """Validate all touched roots before updating any generated Git entries.

    A staged registry with `stage_index: false` validates and writes nothing.
    """
    from dataclasses import replace
    from project_config import load

    root, registry = root.resolve(), registry.resolve()
    try:
        paths = _git(root, "diff", "--cached", "--name-only", "--no-renames", "-z")
        docs = [Path(os.fsdecode(p)) for p in paths.split(b"\0") if p.endswith(b".md")]
        if not docs:
            return 0
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp).resolve()
            _snapshot(root, tree)
            # A parent registry can belong to a different Git repository.
            if registry.is_relative_to(root):
                staged_registry = tree / registry.relative_to(root)
                if staged_registry.exists():
                    registry = staged_registry
            config = load(registry)
            refs = [replace(r, root=tree / r.root.relative_to(root))
                    if r.root.is_relative_to(root) else r for r in config.slices]
            roots = {r.root for r in refs if r.root.is_relative_to(tree)}
            roots.add(tree)
            pending = {}
            for source in sorted(roots):
                if not any((tree / p).is_relative_to(source / "docs") for p in docs):
                    continue
                index = source / "docs/index.json" if config.stage_index else None
                if _validate(source, refs, index):
                    return 1
                if index is not None:
                    pending[index.relative_to(tree)] = index.read_bytes()

            # Publish the entire batch in one Git index transaction. Leave any
            # local edits to a generated file alone, just like edits to Markdown.
            updates = bytearray()
            refresh = []
            dirty = set(_git(root, "diff", "--name-only", "-z").split(b"\0"))
            tracked = set(_git(root, "ls-files", "-z").split(b"\0"))
            for rel, content in pending.items():
                dest = root / rel
                if dest.resolve() != dest:
                    raise ValueError(f"cannot update symlinked index {rel}")
                raw = os.fsencode(rel)
                oid = _git(root, "hash-object", "-w", "--stdin", data=content).strip()
                updates.extend(b"100644 " + oid + b"\t" + raw + b"\0")
                if raw not in dirty and (raw in tracked or not dest.exists()):
                    refresh.append((dest, content))
            if updates:
                _git(root, "update-index", "-z", "--index-info", data=bytes(updates))
            for dest, content in refresh:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content)
        return 0
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        print(f"staged validation failed: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", nargs="?", default=".",
                        type=Path, help="repo root (default: cwd)")
    parser.add_argument("--quiet", action="store_true",
                        help="suppress warnings; only errors")
    parser.add_argument(
        "--index", metavar="PATH", type=Path, default=None,
        help="also write docs/index.json to PATH (only on validator pass)",
    )
    parser.add_argument("--staged", action="store_true", help="validate and index staged docs (no index if the registry sets stage_index: false)")
    parser.add_argument("--registry", type=Path, help="override enclosing project registry")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    registry = args.registry or find_island_registry(root)
    if args.staged:
        if not registry or args.index:
            parser.error("--staged needs a registry and selects index locations automatically")
        return validate_staged(root, registry)
    from project_config import parse_registry
    return _validate(root, parse_registry(registry) if registry else None, args.index, args.quiet)


def _validate(root: Path, refs, index_path: Path | None, quiet: bool = False) -> int:
    reg, registry_issues = build_registry(root)
    issues = list(registry_issues)
    subprojects, roots = (validation_scope(root, refs)
                          if refs is not None else (SUBPROJECTS, [root]))

    for path, source, _kind_override in discover(root):
        if source != "docs":
            continue  # Full schema check applies to docs/** only.
        try:
            doc = parse_frontmatter_md(path)
        except ValueError:
            continue  # already reported
        if doc is not None:
            issues.extend(validate_doc(doc, reg, corpus_root=root,
                                       subprojects=subprojects, match_roots=roots,
                                       shared=roots is None, refs=refs))

    errors = [i for i in issues if i.level == "error"]
    warnings = [i for i in issues if i.level == "warn"]

    for i in errors:
        print(i, file=sys.stderr)
    if not quiet:
        for i in warnings:
            print(i, file=sys.stderr)

    if errors:
        print(f"\n{len(errors)} error(s), {len(warnings)} warning(s)",
              file=sys.stderr)
        return 1
    print(f"OK: 0 errors, {len(warnings)} warnings, "
          f"{len(reg.by_kind_id)} docs registered", file=sys.stderr)

    if index_path is not None:
        index = build_index(root, reg)
        index_path.parent.mkdir(parents=True, exist_ok=True)
        index_path.write_text(
            json.dumps(index, indent=2, sort_keys=False, ensure_ascii=False)
            + "\n"
        )
        print(f"wrote {index_path} "
              f"({index['stats']['docs_count']} docs, "
              f"{index['stats']['haft_count']} haft carriers)",
              file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
