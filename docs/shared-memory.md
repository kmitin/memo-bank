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

Without a pin, the server reads the Markdown files in the checkout, not the
last commit. An uncommitted, untracked or Git-ignored rule file under
`server/docs/` is served like a reviewed one, and a deleted one is simply left
out. `partial` stays `false` in both cases. A check run by hand beforehand does
not change this: the checkout can be edited afterwards. To close the gap,
[pin the snapshot](#pin-the-snapshot) in the consumer registry.

## Pin the snapshot

Add `memory_snapshot` to the consumer registry, next to `rules_root`:

```json
{"island":"app","version":1,
 "rules_root":"/example/memory/server",
 "memory_snapshot":{"commit":"<full commit id>","required_rule_ids":["server-rules"]},
 "slices":[{"name":"umbrella","root":"/example/app"}]}
```

- `commit` is the full id of the reviewed commit of the memory repository. A
  branch name or a short id is refused.
- `required_rule_ids` lists the shared rules this consumer relies on, at least
  one. Each must be in the shared corpus as a spec or state document with
  `status: active` and `indexed: true`. A missing, draft, deprecated,
  superseded or archived one is refused, and so is one past its `valid_until`
  date, whatever other rules are active. A rule with the same id in the
  consumer's own project does not count.

With the field set, `memobank serve --federation` runs the
[snapshot check](#check-the-snapshot) on the checkout that holds `rules_root`
before it answers anything. `rules_root` must be the `server/` directory at the
top of that checkout. If the check fails, or the field is malformed, or
`rules_root` is absent, the server logs
`shared memory snapshot refused, not serving:` with the reason and exits with a
non-zero status. `--list-tools` is refused in the same way.

When the check passes, the server keeps the shared rules it just verified in
memory and does not read the checkout again in that session. It loads them from
the bytes it compared with the commit, not from a second read of the files. An
edit, an
ignored file, a commit, a pull or the removal of the checkout after the start
changes no answer; `@island` stays `ok`. The consumer's own rules still reload
on every request. A new session runs the check again and is refused if the
checkout no longer matches.

The pin covers `rules_root` and the server only:

- It needs an engine that knows the field. An older engine ignores it and serves
  unchecked, so update the engine first and look for `shared memory verified at`
  in the server log.
- `environment_rules_root` is not pinned and is read from disk as before.
- A required rule's `valid_until` is compared with the date of the start. A
  rule that expires while a session runs stays in its answers, marked
  `expired`.
- `memobank coverage`, `memobank drift`, `memobank validate` and the Git hook
  read the checkout as it is.
- Whoever can edit the consumer registry can change or remove the pin, so keep
  the registry where only the owner writes.
- `--rerank` is unchanged: shared rules are not sent for re-ranking.

## Check the snapshot

The same check can be run by hand, for example before changing the pin. From
the engine's source tree, with the full id of the reviewed commit:

```bash
python scripts/check_memory_snapshot.py --root /example/memory \
    --commit <full commit id> --require-rule server-rules
```

With an installed engine, `python -m memory_snapshot` takes the same options.
Repeat `--require-rule` for every rule that readers rely on. Without it, one
active rule of any id is enough, which does not show that the rule you need is
still in force.

Exit 0 prints `memory_commit` and `content_digest`. Exit 1 prints
`snapshot refused:` and the reason; do not start a reader on that checkout.

It passes only when all of this holds:

- `HEAD` is that commit and nothing is staged.
- `.island-slices.json` and everything under `server/` are the commit's files,
  byte for byte. No file or directory is added or missing, ignored ones
  included, and there is no symlink or submodule. Files hidden from
  `git status` with assume-unchanged or skip-worktree are compared too.
- The registry sets `rules_root` to `server`, as a relative path; `server/`
  passes validation and at least one rule in it has `status: active`.
- Every required rule is an active, indexed spec or state document under
  `server/docs/` that has not passed its `valid_until` date. A refusal names
  each one that is not, with the reason, for example
  `server-rules (status draft)`, `server-rules (missing)` or
  `server-rules (expired, valid_until 2020-01-01)`.
- The server loads every Markdown file it reads under `server/docs/`. A file
  with damaged or missing frontmatter is otherwise dropped without an error.
  Spec-source documents (`docs/adr/`, `docs/superpowers/specs/` and
  `docs/superpowers/plans/`) need none, so do not keep rules there: a damaged
  one in those directories is not detected. The same holds for a damaged
  `server/docs/CONTEXT.md` when `server/CONTEXT-MAP.md` exists.

A stray file such as `.DS_Store` under `server/` is refused. So is a checkout
whose line endings or filters changed the bytes, even if `git status` is clean.

Validation and loading run on a private temporary copy of the bytes that
matched the commit, removed when the check ends. A file that is edited and put
back while the check runs therefore cannot reach a reader. For the same reason a
trunk registry that names `server` by an absolute path is refused.

What it does not cover:

- Run by hand, it checks one moment. A later edit, pull or checkout changes
  what an unpinned server reads. A [pinned](#pin-the-snapshot) server holds what
  it verified at startup.
- Run by hand, it does not check which directory a consumer registry points at.
  Use `server/` inside the checkout you checked. A pinned server derives the
  checkout from `rules_root` itself.
- It does not check that a required rule applies to any particular path, only
  that the rule is in force.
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

This describes an unpinned registry. With a [pin](#pin-the-snapshot), a server
does not start while the checkout is missing, and one already running keeps
answering from the rules it verified.

## Switch and roll back

Keep each approved commit in its own directory, for example a separate clone,
and do not change a directory while a session reads it. To move to a new commit,
check its directory, point the consumer registry's `rules_root` at its `server/`,
set `memory_snapshot.commit` to the new commit when the registry is pinned, and
start a new session. Sessions already running keep the path they started with,
and a pinned one keeps the rules it verified. To roll back, check the previous
directory, point the registry and the pin back and start a new session.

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
