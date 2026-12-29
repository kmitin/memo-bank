---
name: memo-bank-query
description: >-
  Load the governing spec/contract for a file or topic from a project's memo-bank
  (a read-only MCP docs corpus) BEFORE reading code or editing. Use this in any
  repo that has a .island-slices.json or a memo-bank MCP server, whenever you are
  about to edit a file, or are asked "what governs X", "is there a spec for Y",
  "what's the contract for Z", "how does this work here", or before changing
  unfamiliar code. Prefer it over grepping docs by hand: it resolves the
  precedence-ordered governing doc in ~2 reads. Do NOT skip it because a change
  "looks small" — a governing spec may forbid exactly what you're about to do.
---

# Querying a memo-bank

A memo-bank is a **read-only** corpus of project docs served over MCP. It answers
"what rules govern this code?" precisely, so you load the contract *before* you
touch the code rather than after you've broken it.

In these projects **specs are contracts and code follows them**. If a spec governs
the path you're editing, satisfy it; if you're about to violate it, stop and say so.

## Is a memo-bank available here?

Look for `.island-slices.json` at the repo root, or `mcp__memo-bank__docs_*` tools.
If neither exists, this skill doesn't apply — say so rather than inventing rules.

Two ways to reach it:
- **MCP tools** — `mcp__memo-bank__docs_*` (preferred when present).
- **The installed CLI** — `memobank serve|validate|drift|coverage` (often at
  `.venv/bin/memobank`); for one-off queries the Python API works too:
  `memo_bank.load_federation(memo_bank.parse_registry(Path(".island-slices.json")))`
  then `fed_resolve_path(fed, path)` / `fed_search_live(fed, query)`.

## Pick the entry point by what you have

### Editing a specific file → `docs_resolve_path` (the common case, ~2 reads)
1. Call `docs_resolve_path` with the registry-relative path or a named `slice` and
   its relative `path`. Use the explicit form on `slice_required`.
2. Read the closest match and relevant inherited rules. Pass each result's
   `corpus` and `id` to `docs_get` or `docs_get_section`. The `document_path`
   points at the Markdown from the registry directory or an external root.
3. Check `partial` before declaring a gap. Report unavailable sources.
   With `shared_only`, follow the inherited rules and flag missing project
   documentation. With `uncovered`, report the gap without inventing rules.

### A concept or question → expand first, then `docs_search_live`
Search ranks **by words**: order and duplicates don't matter, and rare words count
more. English word forms match (`deploy` finds `deployed`); synonyms and
abbreviations do not (`auth` does NOT match `authentication`). So the query should
contain the corpus's actual words.
1. **Expand with domain synonyms before searching.** Add the concrete terms the
   docs plausibly use — e.g. for "login" → `authentication auth login session token
   signature`; for "crawling reviews" → `refresh fetch ingest cache stale quota`.
2. `docs_search_live(<expanded query>)` → up to ten ranked pointers. Pick by title
   and `snippet` (up to three matching lines with their section names), then
   `docs_get` the best one. Compare scores within one answer only.
3. Unsure of the vocabulary? `docs_list` first and reuse its tags.
4. Read what the answer says beside `results`:
   - `drafts` → unapproved docs on the topic. They are **not rules**: tell the user
     one exists instead of following it.
   - `archive_matches` above 0 → `docs_search_archive` has history on the topic.

**If the response has a `rerank` block**, the server runs semantic re-ranking
(`serve --rerank jev`): plain-language queries work without expansion, and hits
carry `relevance` (0–1). Read `rerank.governing_doc_found`:
- `true` → the top hit is the doc to read.
- `false` → **no hot doc covers this topic**. Report it as undocumented; don't
  adopt a low-relevance hit as the governing spec.
- `null` with `status: failed` → re-ranking was unavailable and the results are
  ranked by words only, so fall back to steps 1–3.

### Need a bounded bundle → `docs_compose_context`
`docs_compose_context(question=… | path=… | tags=[…], budget_tokens=N)` assembles a
budget-bounded set of sections. Use it when one doc isn't enough but the whole
corpus is too much.

**About to edit a file?** Pass its `path` with `purpose: "edit"`. Each doc then
gives its whole Contract and Restrictions, nearest doc first, instead of one
section that is often the Problem. Leave `purpose` out for questions and reading.
- Only the headings `Contract`, `Restrictions` and `Restrictions (admissibility)`
  count, case ignored. A heading written differently, e.g. with closing `#`s, is
  not picked up. A doc with none of them gives one ordinary section, chosen as in
  general mode.
- `references` lists every doc that governs the path, with its `corpus` and `id`.
- An ID in `omitted_for_budget` has at least one section that did not fit, even if
  its Contract is in `sections`. Read that doc with `docs_get` before you edit.
  If the ID is listed under more than one `corpus` in `references`, read each.
- `mode: "id_list"` has two causes, so check `reason`: the first section did not
  fit the budget, or nothing matched. In the first case read the `references` one
  by one, or ask again with a larger `budget_tokens`.

### Other tools
- `docs_list(subproject?, kind?)` — survey what exists.
- `docs_search_archive(query)` — cold history: what we used to do and why it changed.
- `docs_resolve_term(term)` — ground an ambiguous term in this project's vocabulary
  before assuming what it means.

## Restrictions

- **Read-only.** The memo-bank never writes docs; authoring a spec is a separate,
  deliberate act (use the project's `docs/_templates/spec-template.md`).
- **Don't fabricate coverage.** A miss means no approved doc — report the gap, and
  any matching draft.
- **Trust precedence.** `resolve_path` already ranks by specificity; read the top
  hit before broadening to search.
- **Specs are implementation-independent.** If you author or update one, keep the
  contract abstract and put concrete file/class references only in its final
  "Code references" section.

## Keeping the corpus honest

Two non-blocking loops usually run on commit — `memobank coverage` (code being
edited that no spec governs) and `memobank drift` (governing docs whose code
changed since their `last_reviewed`). If you make a substantial change to a
governed area, check drift and refresh the doc alongside the code.
