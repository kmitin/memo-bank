# Shared memory: one rule for several projects

Several projects can read the same reviewed rule while each keeps its own local
contracts. The shared rules live in their own Git repository; each project binds
to it through its registry.

## What goes where

- A rule about one project stays in that project.
- Only a reviewed common rule enters the shared repository. A matching topic in
  search does not make a rule common, and nothing is promoted from chat history.

## The registry pair

At the root of the memory repository, as `.island-slices.json`:

```json
{"island":"memory","version":1,"rules_root":"server","slices":[]}
```

The shared rules are under `server/docs/`, with `subproject: "@island"`. Their
`applies_to` paths are relative to the project that reads them.

For each consumer, a separate registry:

```json
{"island":"app","version":1,"rules_root":"/example/memory/server","slices":[{"name":"umbrella","root":"/example/app"}]}
```

Keep this file private to the session and use absolute roots, so that a nested
worktree cannot redirect a relative binding. A project without `rules_root`
reads none of the shared rules.

In a project that already has a registry, keep its slice names, parent
relationships and source globs. If it already uses `rules_root`, keep that value
and resolve the conflict before adopting the shared rules. Use
`environment_rules_root` only for rules common to the entire environment.

## Limit

The server reads the Markdown files in the checkout, not the last commit. An
uncommitted, untracked or Git-ignored rule file under `server/docs/` is served
like a reviewed one, and a deleted one is simply left out. `partial` stays
`false` in both cases. Check the checkout before a reader uses it.

## Check the snapshot

From the engine's source tree, with the full id of the reviewed commit:

```bash
python scripts/check_memory_snapshot.py --root /example/memory --commit <full commit id>
```

Exit 0 prints `memory_commit` and `content_digest`. Exit 1 prints
`snapshot refused:` and the reason; do not start a reader on that checkout. The
script is not part of the installed `memobank` command, and the server does not
run it.

It passes only when all of this holds:

- `HEAD` is that commit and nothing is staged.
- `.island-slices.json` and everything under `server/` are the commit's files,
  byte for byte. No file or directory is added or missing, ignored ones
  included, and there is no symlink or submodule. Files hidden from
  `git status` with assume-unchanged or skip-worktree are compared too.
- The registry sets `rules_root` to `server`, `server/` passes validation and at
  least one rule in it has `status: active`.
- The server loads every Markdown file it reads under `server/docs/`. A file
  with damaged or missing frontmatter is otherwise dropped without an error.
  Spec-source documents (`docs/adr/`, `docs/superpowers/specs/` and
  `docs/superpowers/plans/`) need none, so do not keep rules there: a damaged
  one in those directories is not detected. The same holds for a damaged
  `server/docs/CONTEXT.md` when `server/CONTEXT-MAP.md` exists.

A stray file such as `.DS_Store` under `server/` is refused. So is a checkout
whose line endings or filters changed the bytes, even if `git status` is clean.

What it does not cover:

- It checks one moment. A later edit, pull or checkout changes what a running
  server reads.
- It does not check which directory a consumer registry points at. Use
  `server/` inside the checkout you checked.
- It does not compare files outside `server/` and the registry, apart from
  refusing staged changes, and it does not check any consumer's local rules.
- It does not check that a term map can be read. With a committed term map whose
  YAML is malformed, the check passes and the server loads no terms from it.
- It trusts the local Git object database and the engine running the check.

## Check and serve

Validate the shared corpus itself:

```bash
memobank validate /example/memory/server
```

Serve one consumer:

```bash
memobank serve --federation /example/private/app.json
```

With an external registry, always pass the slice and a path relative to it:
`docs.resolve_path(path="src/deploy.py", slice="umbrella")`. Local rules come
first, inherited ones after them. `docs.get` and `docs.get_section` take
`corpus="@island"` for a shared rule.

## When the shared checkout is missing

Answers carry `partial: true` and list `@island` in `slice_status` as
`unreachable`. The exception is `docs.get` or `docs.get_section` with another
`corpus` selected, which reports `partial: false`. `docs.resolve_path`, and
`docs.compose_context` when given a path or slice, also return
`unavailable: ["@island"]`; for a path, `coverage` is `incomplete`. Do not treat
a partial answer as the full set of rules. The coverage backlog is left as it
was. Restoring the checkout is enough; the server does not need a restart.

## Switch and roll back

Keep each approved commit in its own directory, for example a separate clone,
and do not change a directory while a session reads it. To move to a new commit,
check its directory, point the consumer registry's `rules_root` at its `server/`
and start a new session. Sessions already running keep the path they started
with. To roll back, check the previous directory, point the registry back and
start a new session.

## Commit rules without a generated index

By default the pre-commit validation also stages a `docs/index.json` for every
corpus it validates, so two writers who edit different rule files still conflict
on that one file. A memory repository can turn this off. First install an engine
that supports the field, wherever the hook runs; an older engine ignores it and
keeps staging the index. Then add it to the memory repository's registry:

```json
{"island":"memory","version":1,"rules_root":"server","slices":[],"stage_index":false}
```

With `false`, a commit that stages Markdown under `docs/` is still validated and
an invalid staged document still blocks it, but no index is written or staged.
The value must be `true` or `false`; absent means `true`.

- The hook takes the value from the staged registry, not from an unstaged edit.
  A registry that the committing repository does not track, such as one in a
  parent directory, is read from disk.
- An `index.json` that is already tracked stays as it is and is no longer
  updated. Remove it in a reviewed commit if it should not remain.
- `memobank validate <root> --index <path>` still writes an index on request.
  In a reader checkout, an index written under `server/` that is not part of the
  commit makes the [snapshot check](#check-the-snapshot) refuse it, for example
  with `untracked file: server/docs/index.json` (`ignored file:` if Git ignores
  it).

## Promote a rule

1. Each writer works in their own branch and worktree and commits through the
   hook. In the memory repository this leaves an untracked
   `.memobank-backlog.json` at its root; add that name to its `.gitignore`. The
   file is outside `server/`, so the snapshot check is not affected.
2. The owner reviews each proposal.
3. Integrate one proposal at a time: fast-forward the first, rebase the next onto
   it, then validate the result, because the hook sees only what each writer
   staged:

   ```bash
   memobank validate <worktree>/server
   ```

4. If two proposals change the same rule, Git stops with a conflict. Do not
   resolve it mechanically; the owner reviews the combined text.
5. Before readers move to the new commit, [check its snapshot](#check-the-snapshot)
   and run a smoke test from each consumer: resolve a path that the changed rule
   governs and confirm the answer names the rule and is not `partial`.
