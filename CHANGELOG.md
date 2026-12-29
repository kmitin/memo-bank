# Changelog

## Unreleased

- Rank every search with SQLite's built-in full-text engine (FTS5, BM25), in
  memory. Rare words count more, English word forms match, and text in any
  alphabet can be found. A document's exact ID comes first.
- Show up to three matching lines with their section names in `snippet`.
- `docs.search_live` lists up to three matching `drafts`, marked as not a rule,
  and counts `archive_matches`, the archive documents that match as well.
- Return ten results in total. A project with several sources used to return up
  to ten from each.
- A registry can set `stage_index: false`: the hook still validates staged docs
  but writes and stages no index. The default is `true`.
- `docs.compose_context` takes `purpose: "edit"`, which returns each governing
  document's whole Contract and Restrictions, nearest first, within the budget.
  The default output is unchanged.
- Add `scripts/check_memory_snapshot.py`, which refuses a shared memory checkout
  that is not the approved commit. `--require-rule ID` also refuses it unless
  that rule is active in it and has not passed its `valid_until` date.
  Installed, the same check runs as `python -m memory_snapshot`. The check
  validates and loads a private copy of the bytes it compared, so a trunk
  registry must name `server` by a relative path.
- A consumer registry can set `memory_snapshot` (`commit` and
  `required_rule_ids`) for its `rules_root`. `memobank serve --federation` then
  runs that check at startup, refuses to start if it fails, and serves the
  verified shared rules from memory for the whole session. Without the field
  nothing changes.
- Add a [guide to sharing reviewed rules](docs/shared-memory.md) between
  projects.

Changed answers: in direct mode (`--corpus`), `docs.search_live` returns
`results`, `drafts` and `archive_matches` instead of a bare list. Scores are on a
new scale and can be compared only within one answer. Search needs a Python whose
SQLite includes FTS5; file lookup works without it. In direct mode, a
`purpose: "edit"` answer for a path also carries `references`.

## 0.5.0

- Resolve a file to its exact Markdown documents across the environment,
  island and every project on its branch. Exact file matches come first
  within a project. Use the returned corpus and ID to open a document.
- Track coverage by project and path. Shared rules stay visible while the
  project gap remains open. Missing sources mark affected checks incomplete
  and preserve existing backlog entries.
- Read saved Markdown for live queries. Only active, indexed specs and state
  documents govern files. Expired rules continue to apply and prompt review.
- Validate staged Markdown in nested projects and stage the corresponding
  indexes together. Preserve local edits during a partial commit.

Existing flat registries continue to work. To adopt the new behavior,
[refresh the Git hook](SCAFFOLDING.md#upgrade-an-existing-hook) in each
repository and [configure shared rules](SCAFFOLDING.md#share-documentation-across-projects)
where needed. Restart the MCP server after updating the engine or registry.
