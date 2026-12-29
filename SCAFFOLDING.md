# Scaffolding a project — handoff

How to adopt the memo-bank in a new repo. The engine is **installed, never
vendored**: the project ends up holding only its own config, corpus and templates.

## The four commands

```bash
cd <project>
git init                                    # both loops need git

python3 -m venv .venv
.venv/bin/pip install -e ~/Projects/memo-bank

.venv/bin/memobank init --target . --island <name> --slice umbrella=. \
    --source-glob 'src/**'                  # repeat --slice / --source-glob as needed

.venv/bin/memobank validate . --index docs/index.json
```

`init` also installs the pre-commit hook into `.git/hooks` (hence `git init` first).
It never overwrites a hook that isn't memo-bank's; `init --force` replaces an older
memo-bank hook (and rewrites the other scaffold files). In a fresh clone with no
custom hook, run `make install-hooks` after Git initialization.

## The three decisions

| decision | guidance |
|---|---|
| `--island <name>` | the project name; cosmetic |
| `--slice name=root` | one per docs corpus. Single repo → `umbrella=.`. Multi-repo/monorepo → one per subproject (e.g. `api=services/api`) |
| `--source-glob` | what the **coverage loop** treats as "source needing a governing spec". Code → `src/**`. Content/writing → `content/**`, `posts/**`. Unsure → take the default and change the one line later |

## What the project gets — and doesn't

```
.island-slices.json                   config (the whole adoption contract)
AGENTS.md                             agent entry point; both loops baked in
Makefile                              targets calling `memobank` (PATH, else .venv)
.mcp.json                             merged — other servers preserved
hooks/pre-commit                      versioned hook; `make install-hooks` copies it in
docs/{specs,state,archive}/           corpus skeleton, per slice
docs/_templates/spec-template.md      authoring template
docs/specs/schema-frontmatter-v1.md   the canonical schema (now the project's own)
```

**Zero engine files.** Nothing to fork, nothing to age out of sync. The hook looks for `memobank` on PATH, in the island's `.venv/bin`, then at `$MEMOBANK`.

The hook validates staged Markdown in each affected `docs/` tree, including
registered projects nested in a monorepo. If validation fails, the commit stops
and no generated index is staged. On success, the hook stages the corresponding
`docs/index.json` files and leaves unstaged edits and untracked copies alone.
If the registry sets `stage_index: false`, the hook validates the same files but
writes and stages no index.
Live MCP queries read saved Markdown. Coverage and drift remain advisory.

## Upgrade an existing hook

Update the installed engine first. Check both `hooks/pre-commit` and the active
Git hook for customizations. Run `git config --get core.hooksPath` to check for
a custom hook directory. The scaffold's `make install-hooks` overwrites
`.git/hooks/pre-commit`.

For an unmodified scaffold using the default Git hook directory, run these
commands in the consuming repository. Replace the source path with your
updated memo-bank checkout.

```bash
cp /path/to/memo-bank/hooks/pre-commit hooks/pre-commit
make install-hooks
git diff -- hooks/pre-commit
```

Commit the versioned hook so other clones can install it too. Repeat the
installation in each separate Git repository that hosts a project.

For a custom hook, keep its existing checks. Save the updated memo-bank script
as `hooks/memo-bank-pre-commit` and add the following line before the active
hook's final success exit. Skip `make install-hooks` for this setup.

```sh
sh "$(git rev-parse --show-toplevel)/hooks/memo-bank-pre-commit" || exit $?
```

## Verify

```bash
.venv/bin/memobank validate . --index docs/index.json   # expect 0 errors
.venv/bin/memobank drift    --registry .island-slices.json
.venv/bin/memobank coverage --mode staged --registry .island-slices.json
```
A fresh scaffold validates clean and both loops run non-blocking (always exit 0).

Add to `.gitignore`: `.venv/`, `.memobank-backlog.json`.

## Then

Author the first spec in `docs/specs/` against the template — five sections
(Problem · Contract · Restrictions · Open threads · Code references),
implementation-independent, concrete refs only in the last one. The coverage loop
will tell you what else wants a spec as you edit; the drift check will tell you
when one has gone stale.

Querying is a **global skill** (`~/.claude/skills/memo-bank-query/`) — available in
every project, no per-project setup.

## Known gaps

- **MCP needs a session restart** — `.mcp.json` is read at startup.
- `mcp` is pinned `<2` (2.x changes the `Server` API; untested).

## Migrating a project that vendored an older engine

Install the engine, repoint `.mcp.json` / Makefile / hook at `memobank`, move
instance files out (corpus tests → `tests/`, eval data → `eval/`), delete the
vendored engine directory, then verify as above.

## Share documentation across projects

To keep reviewed common rules in their own Git repository, see
[Shared memory](docs/shared-memory.md).

Point each island's `.island-slices.json` at the environment it uses. Both optional
rule roots contain their own `docs/`. Relative paths start beside the registry.

```json
{
  "island": "commerce",
  "environment_rules_root": "../work-rules",
  "rules_root": "policies",
  "slices": [
    {"name": "checkout", "root": "checkout"},
    {"name": "api", "root": "checkout/api", "parent": "checkout"},
    {"name": "refunds", "root": "checkout/api/refunds", "parent": "api"},
    {"name": "web", "root": "checkout/web", "parent": "checkout"}
  ]
}
```

Point other Work registries at the same environment directory. Leave it out
for an independent project. In shared frontmatter quote the subproject value
(`"@environment"` or `"@island"`). Use `applies_to: ["**"]` for all descendants.
Each child names its immediate parent. Flat registries need no migration.
Restart the server after changing the registry.
