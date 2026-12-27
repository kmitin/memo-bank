"""`memobank init` — prepare a project to use the memo-bank.

The engine is a separate, installed package; a project holds only what is
genuinely *its own*: the slice/config registry, its corpus, its AGENTS.md, and
the authoring templates. No engine code is copied into the project, so there is
no forked engine to age independently — the version drift that bit a second
adopter and motivated packaging.

What this writes into the target:
  .island-slices.json                   project config (slices, source_globs, schema)
  AGENTS.md                             from the template — both agent loops baked in
  <slice>/docs/{specs,state,archive}/   the corpus skeleton, per slice
  docs/_templates/spec-template.md      authoring template (validator-skipped), with the
                                        subproject enum rendered from the slice names
  docs/specs/schema-frontmatter-v1.md   the canonical schema (a corpus doc the project owns)
  Makefile                              thin targets calling the installed `memobank`
                                        (PATH, else the project's .venv)
  hooks/pre-commit                      the hook, versioned so every clone can install it
  .git/hooks/pre-commit                 installed when the target is a git repo; a
                                        project's own hook is never clobbered
  .mcp.json                             merged — never clobbers other servers
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent          # the engine repo root
TEMPLATES = HERE / "templates"

# Engine asset -> where it belongs in the target. These become the project's own
# content once written (it authors against them); the engine only seeds them.
# The spec template is rendered, not copied: its subproject enum is this project's
# slice names. The schema is copied verbatim.
SPEC_TEMPLATE = ("spec-template.md", "docs/_templates/spec-template.md")
ASSETS: dict[str, str] = {
    "schema-frontmatter-v1.md": "docs/specs/schema-frontmatter-v1.md",
}
HOOK = "hooks/pre-commit"   # engine-relative source and project-relative destination

MAKEFILE = """\
# memo-bank targets — the engine is the installed `memobank` package, not vendored.
# `memobank` on PATH, else this project's .venv; override with `make MEMOBANK=...`.
MEMOBANK ?= $(or $(shell command -v memobank 2>/dev/null),.venv/bin/memobank)

.PHONY: validate index coverage-loop drift-check docs-check serve install-hooks

validate: ## frontmatter + cross-ref validator over the corpus; refreshes docs/index.json
\t$(MEMOBANK) validate . --index docs/index.json

index: validate ## regenerate docs/index.json (alias of validate)

coverage-loop: ## demand-driven coverage loop — uncovered changed code (non-blocking)
\t$(MEMOBANK) coverage --mode staged --registry .island-slices.json

drift-check: ## stale-spec drift — governed code changed since last_reviewed (non-blocking)
\t$(MEMOBANK) drift --registry .island-slices.json

docs-check: validate drift-check coverage-loop ## all three docs checks

serve: ## run the read-only MCP server
\t$(MEMOBANK) serve --federation .island-slices.json

install-hooks: ## install the memo-bank pre-commit hook into this repo
\tcp hooks/pre-commit .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit hooks/pre-commit
"""


def render_registry(island: str, slices: list[tuple[str, str]],
                    source_globs: list[str] | None = None,
                    eval_refs: dict | None = None, schema: str | None = None) -> str:
    d: dict = {
        "island": island,
        "version": 1,
        "slices": [{"name": n, "root": r} for n, r in slices],
        "source_globs": source_globs or ["src/**"],
        "schema": schema or "docs/specs/schema-frontmatter-v1.md",
    }
    if eval_refs:
        d["eval"] = eval_refs
    return json.dumps(d, indent=2) + "\n"


def render_agents(template_text: str, island: str, slices: list[tuple[str, str]]) -> str:
    body = template_text
    if body.lstrip().startswith("<!--"):          # drop the template's instruction header
        body = body.split("-->", 1)[1].lstrip("\n")
    body = body.replace("REPLACE-project-name", island)
    rows = "\n".join(f"| {n} | `{r}` | (describe {n}) |" for n, r in slices)
    body = body.replace("| REPLACE | REPLACE (repo-relative root) | REPLACE |", rows)
    body = body.replace("REPLACE", "TODO")        # remaining prose blocks → TODO for the human
    return body


def render_spec_template(template_text: str, slices: list[tuple[str, str]]) -> str:
    """The authoring template, with its subproject enum set to this project's slices."""
    return template_text.replace("{{subprojects}}", " | ".join(n for n, _ in slices))


def render_mcp(existing: str | None, target: Path) -> str:
    """Merge the memo-bank server into an existing .mcp.json (never clobber others).

    Points at the installed console script, so the project carries no engine path."""
    data = json.loads(existing) if existing else {}
    servers = data.setdefault("mcpServers", {})
    servers.setdefault("memo-bank", {
        "command": "memobank",
        "args": ["serve", "--federation", str(target / ".island-slices.json")],
    })
    return json.dumps(data, indent=2) + "\n"


def render_makefile() -> str:
    return MAKEFILE


def install_hook(target: Path, hook_text: str, force: bool = False) -> None:
    """Install the pre-commit hook into target/.git/hooks.

    A project's own hook is never clobbered. An older memo-bank hook (e.g. the
    vendored-engine one that silently no-ops) is replaced only with `force`."""
    rel = ".git/hooks/pre-commit"
    if not (target / ".git").is_dir():
        print("  no .git here — after `git init`, run `make install-hooks`", file=sys.stderr)
        return
    dest = target / rel
    if dest.exists():
        current = dest.read_text(errors="replace")
        if current == hook_text:
            return
        if "memo-bank" not in current:
            print(f"  skip (exists, not a memo-bank hook): {rel} — call hooks/pre-commit "
                  "from it yourself", file=sys.stderr)
            return
        if not force:
            print(f"  skip (exists): {rel} — `make install-hooks` or --force to update",
                  file=sys.stderr)
            return
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(hook_text)
    dest.chmod(0o755)
    print(f"  installed {rel}", file=sys.stderr)


def scaffold_docs(target: Path, slices: list[tuple[str, str]]) -> None:
    for _, root in slices:
        for sub in ("specs", "state", "archive"):
            d = target / root / "docs" / sub
            d.mkdir(parents=True, exist_ok=True)
            (d / ".gitkeep").touch()


def plan_writes(slices: list[tuple[str, str]]) -> list[str]:
    """Target-relative paths this scaffold creates — config + docs only, no engine."""
    out = [".island-slices.json", "AGENTS.md", "Makefile", ".mcp.json", HOOK,
           SPEC_TEMPLATE[1], *ASSETS.values()]
    for _, root in slices:
        for sub in ("specs", "state", "archive"):
            out.append(f"{(Path(root) / 'docs' / sub).as_posix()}/")
    return out


def run(target, island: str, slices: list[tuple[str, str]],
        source_globs: list[str] | None = None, dry_run: bool = False,
        force: bool = False, engine: Path | None = None) -> int:
    target = Path(target)
    engine_root = Path(engine) if engine else HERE
    templates = engine_root / "templates"

    if dry_run:
        print(f"[dry-run] prepare {target} for the memo-bank ({len(slices)} slice(s)) "
              f"— no engine code is copied:", file=sys.stderr)
        for rel in plan_writes(slices):
            print(f"  + {rel}", file=sys.stderr)
        return 0

    def _write(rel: str, text: str, mode: int | None = None) -> None:
        p = target / rel
        if p.exists() and not force:
            print(f"  skip (exists): {rel}", file=sys.stderr)
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        if mode is not None:
            p.chmod(mode)

    _write(".island-slices.json", render_registry(island, slices, source_globs))
    _write("AGENTS.md", render_agents((templates / "AGENTS.template.md").read_text(),
                                      island, slices))
    _write("Makefile", render_makefile())
    _write(SPEC_TEMPLATE[1], render_spec_template(
        (templates / SPEC_TEMPLATE[0]).read_text(), slices))
    hook_text = (engine_root / HOOK).read_text()
    _write(HOOK, hook_text, mode=0o755)
    install_hook(target, hook_text, force=force)
    scaffold_docs(target, slices)
    for asset, dest in ASSETS.items():
        p = target / dest
        if p.exists() and not force:
            print(f"  skip (exists): {dest}", file=sys.stderr)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(templates / asset, p)

    mcp = target / ".mcp.json"
    mcp.write_text(render_mcp(mcp.read_text() if mcp.exists() else None, target))

    print(f"prepared {target} — the engine stays in the installed package. Next:", file=sys.stderr)
    print("  make validate      # writes docs/index.json", file=sys.stderr)
    print("  make docs-check    # validate + drift + coverage", file=sys.stderr)
    print("  author docs/{specs,state,archive}/ against docs/_templates/spec-template.md", file=sys.stderr)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--target", type=Path, required=True)
    ap.add_argument("--island", required=True)
    ap.add_argument("--slice", action="append", default=[], metavar="name=root",
                    help="repeatable; e.g. --slice umbrella=. --slice api=services/api")
    ap.add_argument("--source-glob", action="append", default=[], dest="source_globs")
    ap.add_argument("--engine", type=Path, default=None,
                    help="engine repo to read templates from (default: this install)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    slices = [(s.split("=", 1)[0], s.split("=", 1)[1]) for s in args.slice] or [("umbrella", ".")]
    return run(args.target, args.island, slices, source_globs=args.source_globs or None,
               dry_run=args.dry_run, force=args.force, engine=args.engine)


if __name__ == "__main__":
    raise SystemExit(main())
