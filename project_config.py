"""Project config for the memo-bank engine — the single adoption contract.

Reads the extended .island-slices.json (slices + source_globs + eval refs +
schema) into a typed ProjectConfig so engine code carries no project literals.
All extended fields are optional with defaults: a pre-existing registry loads
and behaves exactly as before.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

SHARED_ROOTS = {"@environment": "environment_rules_root", "@island": "rules_root"}
COMMIT_ID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")  # full SHA-1 or SHA-256 id


@dataclass(frozen=True)
class MemorySnapshot:
    """The approved commit of the shared checkout that `rules_root` points into."""
    commit: str
    required_rule_ids: tuple[str, ...]


class MemorySnapshotConfigError(ValueError):
    """The consumer requested a pin but did not supply a valid one."""


def _memory_snapshot(data: dict) -> MemorySnapshot | None:
    """Absent means unpinned. Anything present but malformed is an error, never unpinned."""
    if "memory_snapshot" not in data:
        return None
    pin = data["memory_snapshot"]
    if not isinstance(pin, dict) or set(pin) != {"commit", "required_rule_ids"}:
        raise MemorySnapshotConfigError(
            "memory_snapshot must be an object with exactly commit and required_rule_ids")
    if not data.get("rules_root"):
        raise MemorySnapshotConfigError("memory_snapshot needs rules_root")
    commit, ids = pin["commit"], pin["required_rule_ids"]
    if not isinstance(commit, str) or not COMMIT_ID.fullmatch(commit):
        raise MemorySnapshotConfigError(
            f"memory_snapshot.commit must be a full commit id, got {commit!r}")
    if (not isinstance(ids, list) or not ids
            or any(not isinstance(i, str) or not i or i != i.strip() for i in ids)
            or len(set(ids)) != len(ids)):
        raise MemorySnapshotConfigError(
            f"memory_snapshot.required_rule_ids must be a non-empty list of distinct rule ids, got {ids!r}")
    return MemorySnapshot(commit, tuple(ids))


@dataclass(frozen=True)
class SliceRef:
    name: str
    root: Path
    parent: str | None = None
    registry_root: Path | None = None

    @property
    def shared(self) -> bool:
        return self.name in SHARED_ROOTS


def lineage(refs: list[SliceRef], target: str) -> list[str]:
    """Project through target, regardless of declaration order or disk layout."""
    parents = {r.name: r.parent for r in refs if not r.shared}
    chain = []
    seen = set()
    name = target
    while name is not None:
        if name in seen:
            raise ValueError(f"parent cycle in {target}: {' -> '.join(chain + [name])}")
        if name not in parents:
            raise ValueError(f"{target}: unknown parent or slice {name!r}")
        seen.add(name)
        chain.append(name)
        name = parents[name]
    return chain[::-1]


def _refs(data: dict, base: Path) -> list[SliceRef]:
    refs = [SliceRef(name, (base / data[key]).resolve(), registry_root=base)
            for name, key in SHARED_ROOTS.items() if data.get(key)]
    names = set(SHARED_ROOTS)
    for entry in data.get("slices", []):
        name = entry["name"]
        if not isinstance(name, str) or not name or name in names:
            raise ValueError(f"duplicate, invalid or reserved slice name: {name!r}")
        names.add(name)
        parent = entry.get("parent")
        if parent is not None and not isinstance(parent, str):
            raise ValueError(f"{name}: invalid parent {parent!r}")
        refs.append(SliceRef(name, (base / entry["root"]).resolve(), parent, base))
    for ref in refs:
        if not ref.shared:
            lineage(refs, ref.name)
    return refs


def parse_registry(registry_path: Path) -> list[SliceRef]:
    return load(registry_path).slices


@dataclass
class ProjectConfig:
    registry_path: Path
    island: str
    slices: list[SliceRef]
    source_globs: list[str]
    benchmark_tasks_path: Path | None
    # gold_queries_path and schema_path are part of the adoption contract (a new
    # project declares them) but are not yet consumed by runtime engine code —
    # run_eval/build_corpus gold rewiring is deferred. Exposed, not yet wired.
    gold_queries_path: Path | None
    schema_path: Path | None
    stage_index: bool = True  # False: validate staged docs, stage no index.json
    # Set: `memobank serve --federation` verifies rules_root against it or refuses.
    memory_snapshot: MemorySnapshot | None = None


def load(registry_path: Path) -> ProjectConfig:
    registry_path = Path(registry_path)
    data = json.loads(registry_path.read_text())
    base = registry_path.resolve().parent

    def _resolve(rel: str | None) -> Path | None:
        return (base / rel).resolve() if rel else None

    stage_index = data.get("stage_index", True)
    if not isinstance(stage_index, bool):
        raise ValueError(f"stage_index must be true or false, got {stage_index!r}")
    ev = data.get("eval") or {}
    return ProjectConfig(
        registry_path=registry_path,
        island=data.get("island", "island"),
        slices=_refs(data, base),
        source_globs=list(data.get("source_globs") or ["src/**"]),
        benchmark_tasks_path=_resolve(ev.get("benchmark_tasks")),
        gold_queries_path=_resolve(ev.get("gold_queries")),
        schema_path=_resolve(data.get("schema")),
        stage_index=stage_index,
        memory_snapshot=_memory_snapshot(data),
    )


def owner(refs: list[SliceRef], absolute: Path) -> SliceRef | None:
    """Deepest registered root, including offline slices and shared rule roots."""
    matches = [r for r in refs if absolute.is_relative_to(r.root)]
    if not matches:
        return None
    depth = max(len(r.root.parts) for r in matches)
    deepest = [r for r in matches if len(r.root.parts) == depth]
    return deepest[0] if len(deepest) == 1 else None
