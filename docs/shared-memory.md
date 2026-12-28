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

## Limit

The server reads the Markdown files in the checkout, not the last commit. An
uncommitted, untracked or Git-ignored rule file under `server/docs/` is served
like a reviewed one, and `partial` stays `false`. Keep the shared checkout clean:

```bash
git -C /example/memory status --porcelain --ignored --untracked-files=all -- server
```

No output means Git reports no modified, untracked or ignored file there. It
does not detect edits to files marked skip-worktree or assume-unchanged.
