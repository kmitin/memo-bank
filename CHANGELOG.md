# Changelog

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
