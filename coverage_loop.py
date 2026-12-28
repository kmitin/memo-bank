"""Demand-driven coverage loop — surface uncovered *changed* code as a ranked
spec-wanted backlog. Reads corpora via the federation (read-only); writes demand
state to a tool-owned backlog store. Non-blocking (always exits 0).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import memo_bank as mb  # noqa: E402
from coverage_backlog import LocalBacklogStore, Miss  # noqa: E402
from project_config import load as load_project_config  # noqa: E402

_IGNORE_SUFFIXES = (".md", ".json", ".lock", ".toml", ".yml", ".yaml", ".txt", ".png", ".svg")


def is_code_path(rel: str, source_globs: list[str]) -> bool:
    """True if a repo-relative path is application source per the project's
    source_globs (config-driven; no hardcoded convention)."""
    if rel.endswith(_IGNORE_SUFFIXES):
        return False
    return any(mb._glob_matches(g, rel) for g in source_globs)


def changed_files(root: Path, base: str | None, staged: bool) -> list[str]:
    """Return slice-relative changes. Failed Git comparisons are incomplete."""
    args = ["--cached"] if staged else [f"{base or 'main'}...HEAD"]
    out = subprocess.run(["git", "-C", str(root), "diff", "--relative", "--name-only",
                          "-z", *args, "--", "."], capture_output=True, check=True)
    return [os.fsdecode(p) for p in out.stdout.split(b"\0") if p]


def now_covered(fed, entries) -> list[tuple[str, str]]:
    return [(e.slice, e.path) for e in entries
            if mb.fed_resolve_path(fed, e.path, slice=e.slice).get("coverage") == "project"]


def run(registry_path: Path, base: str | None, staged: bool, store_path: Path) -> dict:
    cfg = load_project_config(registry_path)
    fed = mb.load_federation(cfg.slices)
    store = LocalBacklogStore(store_path)
    gaps, incomplete = [], {}
    for ref in cfg.slices:
        if ref.shared:
            continue
        unavailable = mb.fed_resolve_path(fed, ".", slice=ref.name)["unavailable"]
        if unavailable:
            incomplete[ref.name] = "unavailable: " + ", ".join(unavailable)
            continue
        try:
            files = changed_files(ref.root, base, staged)
        except (subprocess.CalledProcessError, OSError) as exc:
            incomplete[ref.name] = str(exc)
            continue
        for path in files:
            if not is_code_path(path, cfg.source_globs):
                continue
            target = mb.owner(cfg.slices, ref.root / path)
            if target is None:
                incomplete[ref.name] = "ambiguous source root"
            elif target == ref:
                status = mb.fed_resolve_path(fed, path, slice=ref.name)["coverage"]
                if status != "project":
                    gaps.append(dict(slice=ref.name, path=path, coverage=status))
    misses = [Miss(g["path"], g["slice"]) for g in gaps if g["slice"] not in incomplete]
    removals = now_covered(fed, [e for e in store.load() if e.slice not in incomplete])
    res = store.reconcile(misses, removals)
    return {
        "gaps": gaps, "incomplete": incomplete,
        "uncovered": sorted(m.path for m in misses),
        "added": res.added,
        "incremented": res.incremented,
        "removed": res.removed,
        "backlog_size": len(store.load()),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    # Defaults are PROJECT-local (cwd), never engine-local: the engine is installed
    # outside the project, so its own directory must never collect a project's state.
    ap.add_argument("--registry", type=Path, default=Path(".island-slices.json"))
    ap.add_argument("--store", type=Path, default=None,
                    help="backlog store (default: .memobank-backlog.json beside the registry)")
    ap.add_argument("--mode", choices=["ci", "staged"], default="ci")
    ap.add_argument("--base", default="main", help="merge-base ref for --mode ci")
    ap.add_argument("--render", action="store_true", help="print the markdown backlog and exit")
    args = ap.parse_args()

    store_path = args.store or (args.registry.resolve().parent / ".memobank-backlog.json")
    store = LocalBacklogStore(store_path)
    if args.render:
        print(store.render_markdown())
        return 0

    rep = run(args.registry, base=args.base, staged=(args.mode == "staged"),
              store_path=store_path)
    for name, reason in rep["incomplete"].items():
        print(f"⚠ incomplete coverage for {name}: {reason}", file=sys.stderr)
    if rep["uncovered"]:
        print(f"⚠ {len(rep['uncovered'])} changed file(s) lack a project rule "
              f"— added to the spec-wanted backlog ({store_path}):", file=sys.stderr)
        for gap in rep["gaps"]:
            print(f"  - {gap['slice']}:{gap['path']} ({gap['coverage']})", file=sys.stderr)
    elif not rep["incomplete"]:
        print("✓ all changed code paths are covered by a governing spec.", file=sys.stderr)
    print(f"backlog: +{len(rep['added'])} new, ~{len(rep['incremented'])} seen-again, "
          f"-{len(rep['removed'])} satisfied; {rep['backlog_size']} open.", file=sys.stderr)
    return 0  # non-blocking, always


if __name__ == "__main__":
    raise SystemExit(main())
