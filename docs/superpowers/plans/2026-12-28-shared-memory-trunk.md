# Shared memory trunk implementation plan

> **For agentic workers** — Use `superpowers:executing-plans` or `superpowers:subagent-driven-development` during implementation. Track each step with the checkboxes below.

> **Status, 2026-12-29**
> - The owner requested implementation on 2026-12-28, which lifts the first global constraint for engine work.
> - The branch is based on `main` at `a3e1a61` (0.5.0 plus the merged FTS5 search), not `5f2c8dd`.
> - Tasks 1, 2, 3 and 5 are on `feat/shared-memory-trunk`. Task 4 is a candidate on `exp/approved-search-results`, not merged.
> - The private pilot step of Task 2 and the model evaluation of Task 4 were not authorized and were not run.
> - "The expected active rule" in Task 2 was implemented as "the validated `server/` corpus contains at least one active governing document".
> - The snapshot check is a manual preflight that the server does not enforce.

**Goal** — Claude and Codex should read the same approved rule in two projects while each project keeps its own contracts alongside its code.

**Architecture** — One private Git repository per group of authorized readers holds shared Markdown on `main`. Each project runs its own read-only Memo Bank process against its own registry and the same clean memory revision. Writers propose changes in isolated worktrees. SQLite indexes are disposable and local to each process.

**Tech stack** — Python ≥3.11, Git, the existing MCP server, python-frontmatter, PyYAML and pytest. The search experiment uses Python's SQLite FTS5 when available.

**Spec** — [Shared memory roadmap](../../archive/2026-12-27-shared-memory/README.md) · [Git study](../../archive/2026-12-27-shared-memory/git-workflows.md) · [Independent pilot research](../../archive/2026-12-27-memory-trunk/README.md). Local archives may be absent from clean worktrees. The decisions and checks below stand alone.

## Global constraints

- Handoff for planning. No implementation, rollout, changes to private projects, model evaluations or remote writes are authorized by this document.
- Base the first delivery on Memo Bank 0.5.0, commit `5f2c8dd`. Use a fresh checkout for execution. Preserve unrelated edits in the primary checkout and both Claude worktrees.
- Keep eight read-only MCP tools, existing single-project calls and zero additional runtime dependencies. Invalid staged documentation blocks publication. Drift and coverage remain advisory.
- Public examples and tests use synthetic documents. Keep real paths, rule text, ticket logs, credentials and transcripts private. Record only aggregate evaluation results here.
- A project-specific rule stays in its own project. Only a reviewed common rule enters the shared trunk. Topic search cannot assign authority. No automatic promotion from chat history.

## Review focus

1. Identical paths and IDs in two projects must resolve to the right local document and the same inherited rule. Test in task 1.
2. A missing source or an extra ignored Markdown file must never yield a falsely complete, trusted answer. Test in tasks 1 and 2.
3. Two writers adding different documents must retain both changes without a generated-index conflict. Test in task 3.
4. An agent must distinguish a draft-only or archive-only match from an approved answer. Test in task 4.
5. A tiny context budget must retain the governing references without cutting a restriction in half. Test in task 5.

---

## What changes for the user

| Today | First delivery | Later, independently |
|---|---|---|
| 0.5 can load shared rules from a directory. | Two projects use the same reviewed revision, with a repeatable check and rollback. | Add other projects by binding them to an approved source. |
| A project can carry its own copy of a common instruction. | One reviewed edit is visible to both projects on their next refresh. Test disagreement before removing any local copy. | Keep code-specific rules local unless a separate migration is justified. |
| Search and path resolution answer different questions. | The pilot keeps 0.5 ranking and path precedence. | Evaluate the existing FTS5 branch and add an opt-in edit context. |

```text
Writer worktrees → validate → owner review → memory.git / main
                                                │
                                  clean checkout at commit M
                                     /                   \
                    App registry + app/docs       Server registry + server/docs
                              │                             │
                    read-only MCP                  read-only MCP
                    Claude and Codex               Claude and Codex
```

Both arrows use M. They represent two readers of one commit. A submodule is optional when a release must pin a revision. The engine is installed separately.

## Existing work to reuse

- `git show 4128c0a:docs/superpowers/specs/2026-12-28-agent-work-pilot-design.md` gives the existing manual pilot, two client configurations and the proposed ticket trial. It reports four draft-rule lookups. Confirm the approved rule and selected revision independently. Ticket automation is outside this delivery.
- `git show 4390714:eval/search-pick/README.md` records the FTS5 experiment on `feat/better-search`. The branch already has `search_index.py` and MCP integration. Preserve the branch owner's uncommitted follow-ups. No second index implementation.
- `git show 5f2c8dd:tests/test_delivery_paths.py` supplies the two-server harness. Reuse its fixtures and the existing coverage and staged-hook checks.

## Delivery 1 — Prove the shared trunk

**First assignment for Claude once implementation is requested** — Task 1 only. It can run locally without changing any adopting project. Task 2 adds an operational check. Task 3 changes the publication workflow independently.

### Task 1 — Two projects, one rule, one unrelated control

**Files** — Create `tests/test_shared_trunk.py` and `docs/shared-memory.md`. Reuse `tests/conftest.py`, `tests/test_delivery_paths.py`, `project_config.parse_registry(path)` and `memo_bank.load_federation(refs)`. No engine change expected.

- [ ] Write `test_shared_rule_matrix` using temporary App, Server and Control repositories. Give App and Server different local `deploy` specs targeting `src/deploy.py`. Add one active `server-rules` spec under `memory/server/docs/specs/`, with `subproject: "@island"` and `applies_to: ["src/deploy.py", "src/shared.py"]`. Control has no binding. Use a single shared Git commit and distinct client sessions.
- [ ] Run `python -m pytest -q tests/test_shared_trunk.py -k matrix` with the shared binding omitted. Confirm the missing inherited hit. Add the binding to both consumers. The local ID must lead and the inherited ID must follow.

```python
assert [(h["corpus"], h["id"]) for h in answer["results"]] == [
    ("umbrella", "deploy"), ("@island", "server-rules")
]
assert answer["coverage"] == "project" and not answer["partial"]
```

- [ ] Compare the actual Contract text from `docs.get_section` across both projects. Assert distinct local bodies, identical inherited bodies, `shared_only` on `src/shared.py`, and no shared match on `src/other.py`. Control must return no shared hit via resolve, live search, archive search or direct ID. Include a unique archive marker in the shared fixture.
- [ ] Add `test_missing_trunk_preserves_backlog`. Move the shared checkout aside, repeat lookup and staged coverage, assert `partial=true`, `coverage=incomplete`, `unavailable=["@island"]` and unchanged backlog entries. Restore it and verify recovery without a restart.
- [ ] Document the following registry pair. Use absolute roots in private session-specific files so nested worktrees cannot redirect a relative binding. In an external registry always pass the explicit slice and slice-relative path. Preserve existing slice names, parent relationships and source globs in real projects.

```json
{"island":"memory","version":1,"rules_root":"server","slices":[]}
```

```json
{"island":"app","version":1,"rules_root":"/example/memory/server","slices":[{"name":"umbrella","root":"/example/app"}]}
```

Use the first registry at the memory repository root and the second separately for each consumer. Validate the actual `server/` corpus. Introduce `environment_rules_root` only for rules common to the entire environment. If a consumer already uses `rules_root`, preserve it and resolve the binding conflict before adoption.

- [ ] Run `python -m pytest -q tests/test_shared_trunk.py tests/test_delivery_paths.py`. Require all tests green, including the original 6/5/3/2/1 inheritance sequence. Commit only the new test and guide as `test: prove shared rule isolation across projects`.

### Task 2 — Pin the reader and rehearse rollback

**Files** — Create `scripts/check_memory_snapshot.py` and `tests/test_memory_snapshot.py`. Extend `docs/shared-memory.md`. This is a local preflight outside the MCP server.

- [ ] Write `test_verified_snapshot` and `test_snapshot_refuses_extra_inputs`. Cover wrong expected commit, staged changes, modified tracked bytes, an untracked rule, an ignored rule, a symlink outside the checkout, an empty corpus and invalid frontmatter. Run `python -m pytest -q tests/test_memory_snapshot.py` and confirm the missing checker.
- [ ] Implement `check_snapshot(root: Path, expected_commit: str) -> dict[str, str]` in the script. Require the exact full Git commit, compare the set and bytes of served inputs against Git blobs, reject symlinks and extra files under the served root, include registered term sources, and validate `server/` with the trunk registry. Require the expected active rule. Recheck the revision and content digest after validation. Return `memory_commit` and `content_digest`. CLI arguments are `--root` and `--commit`. Return exit 1 with a specific reason on mismatch.
- [ ] Add `test_reader_rollback`. Prepare clean snapshots M1 and M2 with distinct Contract text. Keep the M1 reader running while testing M2. A broken candidate cannot become the selected snapshot. Rebind a fresh session to M2, verify both readers' expected texts, then start a new session at M1. Never mutate the selected directory while sessions use it.
- [ ] Run `python -m pytest -q tests/test_memory_snapshot.py tests/test_shared_trunk.py`. Commit the checker, tests and guide as `feat: verify approved memory snapshots before use`.
- [ ] For an authorized private pilot, use the same pinned engine and memory commit for all four App/Server × Claude/Codex sessions. Keep private connection files outside the projects. Run `docs.resolve_path(slice="umbrella", path="<approved path>")`, then fetch the Contract by corpus and ID. Record project revision, engine revision, memory commit, digest, document ID, first rule and partial flag privately. Require four identical inherited answers, zero control leaks and no contradictory local instructions. Stop on disagreement. Switch the launcher back to the previous verified snapshot to roll back.

### Task 3 — Validate every proposal without committing generated JSON

**Files** — Modify `project_config.py`, `doc_validator.py`, `tests/test_project_config.py`, `tests/test_pre_commit_hook.py` and `docs/shared-memory.md`.

- [ ] Add `test_trunk_skips_index_but_validates_staged_docs`, `test_staged_index_policy_wins` and `test_default_still_stages_index`. Run `python -m pytest -q tests/test_pre_commit_hook.py tests/test_project_config.py`. Confirm the opt-out case fails on 0.5.
- [ ] Add registry field `stage_index: bool = True` to `ProjectConfig`. Reject non-booleans. In `validate_staged(root: Path, registry: Path) -> int`, read the selected staged registry. When false, invoke `_validate(source, refs, None)` for every affected root and skip JSON creation and Git index updates. Preserve explicit `validate --index`, existing tracked files, unrelated staged work and default behavior. Set false only in the new memory repository after the supporting engine is installed.
- [ ] Test two isolated writer worktrees starting from M1. Add different rule files, merge the first by fast-forward, rebase the second, rerun validation and require both IDs once and no generated JSON diff. A same-rule content conflict must require review. A broken staged rule must fail even with a corrected working file.
- [ ] Run `python -m pytest -q tests/test_pre_commit_hook.py tests/test_project_config.py tests/test_doc_validator.py tests/test_delivery_paths.py`. Commit as `feat: allow validated memory commits without generated indexes`. Document owner review, serialized integration and consumer smoke tests before promotion.

## Delivery 2 — Search and useful edit context

### Task 4 — Finish the existing SQLite experiment

**Files** — On a separate integration branch from the agreed search revision, inspect `search_index.py` and modify `memo_bank.py`, `tests/test_memo_bank.py`, `tests/test_search_index.py` and `eval/search-pick/README.md`. Preserve the existing `SearchIndex.search(query, keep, limit=10)` API.

- [ ] Add `test_draft_only_is_not_an_answer`, `test_archive_only_is_not_an_answer` and `test_approved_exact_id_wins`. Compare default live responses with the 0.5 MCP shapes for direct and federated calls. Run `python -m pytest -q tests/test_memo_bank.py tests/test_search_index.py` and record differences before changing the branch.
- [ ] Trial active results and excerpts without draft pointers or archive counts in the default answer. Keep drafts accessible by ID and archives through their own search. Preserve the 0.5 lexical fallback when FTS5 is unavailable. Test Unicode, underscores, duplicate IDs, missing slices, scope before limits, refresh after delete and shared-source exclusion from remote reranking.
- [ ] Run `python -m pytest -q tests/test_memo_bank.py tests/test_search_index.py tests/test_rerank.py tests/test_delivery_paths.py`. Commit the candidate as `fix: separate approved search results from draft discovery`. Keep it off the release path until evaluated.
- [ ] Use the existing frozen choice protocol only when evaluation access is authorized. The recorded candidate improved answerable choices but recognized 48/60 unanswered cases versus 51/60. Require improved mean document choice, neither model losing more than two percentage points and no reduction in correct abstentions against the paired baseline. Record the exact tested revision, response sizes and latency. If this fails, retain 0.5 search. Test descriptions and fuzzy suggestions separately on unseen questions.

### Task 5 — Offer edit-oriented context

**Files** — Modify `memo_bank.py`, `tests/test_memo_bank.py`, `tests/test_delivery_paths.py` and `skills/memo-bank-query/SKILL.md`. This task can ship independently of task 4.

- [ ] Add `test_edit_context_nearest_contract_then_restrictions` and `test_edit_context_tiny_budget`. Run `python -m pytest -q tests/test_memo_bank.py -k edit_context` and confirm the new input is missing.
- [ ] Append `purpose: str = "general"` to both composition functions and `_assemble`. Wire the existing tool schema and both dispatch paths for `general` and `edit`. Preserve current behavior by default. In edit mode return whole Contract then Restrictions sections per governing document, nearest first. Accept the template's `Restrictions (admissibility)` heading. If neither exists, use the existing selection policy. Retain all qualified references and report omissions. An oversized first section returns the ID list.
- [ ] Run `python -m pytest -q tests/test_memo_bank.py tests/test_delivery_paths.py`. On the 120 generated paths require 120 correct first IDs and 120 first Contract sections in edit mode, unchanged general mode and no over-budget body. Commit as `feat: request edit context without changing default composition`.

## Later decisions

| Priority | Start only when | Required proof |
|---|---|---|
| P1 · Separate documentation roots | A project needs its own contracts stored outside its code repo. | Add optional `docs_root` on `SliceRef` defaulting to `root`. Load Markdown from it. Keep ownership, reachability, coverage and drift anchored to code. Test two identical local paths, independent revisions, missing docs and rollback before moving anything. |
| P2 · Review by revision | The pilot records both code and memory commits. | In `drift_check.py`, compare each consumer with its own reviewed code revision. Test same-day commits, deletions, staged edits and unavailable Git history. Report incomplete reads separately from expiry. |
| P2 · Related documents | Authors have validated links worth following. | Add one-hop reverse references within scope. Cycles terminate, ambiguous IDs remain unresolved and no suggestion changes authority. |
| P3 · Semantic search | Held-out paraphrases still fail after local search improvements. | Compare opt-in local embeddings with the best lexical baseline. Require improved recall without worse abstention or cross-project leakage. Keep DuckDB for optional offline analysis. |

## Release and handoff

- [ ] From a clean Git checkout of each candidate run `python -m pytest -q`, `git diff --check` and `sh -n hooks/pre-commit`. Validate each actual corpus root. A zero-document validation is insufficient for the pilot.
- [ ] Report base and candidate commits, changed files, commands and results, failed cases, unrun checks and rollback revision. A separate reviewer repeats acceptance from the candidate commit. The owner chooses when to adopt or merge.
- [ ] Keep live tickets, results and chat history outside the rules corpus. The separate agent-work pilot can evaluate the ticket workflow without blocking this plan.
