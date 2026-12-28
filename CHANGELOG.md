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

Changed answers: in direct mode (`--corpus`), `docs.search_live` returns
`results`, `drafts` and `archive_matches` instead of a bare list. Scores are on a
new scale and can be compared only within one answer. Search needs a Python whose
SQLite includes FTS5; file lookup works without it.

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
