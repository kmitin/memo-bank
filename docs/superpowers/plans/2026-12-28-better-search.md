# Better Search (SQLite FTS5) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `docs.search_live` helps an agent open the right document more often, and says when drafts match.

**Architecture:** A new module, `search_index.py`, builds an in-memory SQLite FTS5 index from loaded documents and returns ranked matches with excerpts. `Corpus` and `Federation` each build one lazily and drop it when a source reloads. Every tool that ranks documents uses it; the old word-count scorer is removed.

**Tech Stack:** Python 3.11+, `sqlite3` from the standard library, pytest.

**Spec:** `docs/superpowers/specs/2026-12-28-better-search-design.md`

## Global Constraints

- Work only in the `feat/better-search` worktree. Do not push: the branch contains the unpushed 0.5.0 commit (kmitin/memo-bank#2).
- memo-bank is public. No private project names, questions, document text or paths in any committed file. Private evaluation data lives in `.superpowers/private/search-eval/`, called `$EVAL` below.
- No new dependency. No file written by search. No network call without `--rerank`.
- FTS5 tokenizer, both tables: `porter unicode61 remove_diacritics 2`. BM25 weights: id 1, title 3, tags 2, body 1.
- `results` holds at most 10 documents, `drafts` at most 3, an excerpt at most 3 lines of at most 200 characters each, joined with ` … `.
- Drafts never appear in `results`, `docs.resolve_path` or `docs.compose_context`, and are never sent to the reranker. Shared rules stay excluded from the reranker.
- Test command: `.venv/bin/python -m pytest -q`, called `pytest` below. It passes with 174 tests before Task 2.

## Review Focus

1. **A question in Russian, or with accents typed in decomposed form,** finds documents containing the same words. (Task 2)
2. **A question containing FTS5 syntax** (`"`, `*`, `AND`, `NEAR(`, `title:`) is plain text and never an SQL error. (Task 2)
3. **A very long pasted question** (5,000 words) returns an answer. (Task 2)
4. **The same id in two sources:** both are returned, each with its own `corpus` and excerpt. (Task 3)
5. **A source that breaks or disappears between two searches** no longer supplies results, and the answer says `partial`. (Task 3)

## Files

| file | change |
|---|---|
| `search_index.py` | new: the only file that knows about SQLite |
| `memo_bank.py` | use the index; remove `_lexical_score`, `_scored_docs`, `_rank_key`, `_hit`, `_search` |
| `pyproject.toml` | add `search_index` to `py-modules` |
| `eval/search-pick/pick.py`, `README.md` | new: the acceptance test, no private content |
| `tests/test_search_index.py` | new |
| `tests/test_memo_bank.py`, `tests/test_rerank.py` | new cases |
| `README.md`, `CHANGELOG.md`, `skills/memo-bank-query/SKILL.md` | describe the new search |

---

### Task 1: New questions and today's score, before any search code

**Files:**
- Create (private, not in git): `$EVAL/corpora/<P1..P7>/docs/**`, `$EVAL/questions.json`
- Create: `eval/search-pick/pick.py`, `eval/search-pick/README.md`

**Interfaces:**
- Produces: `pick.py --engine DIR --data DIR --label NAME [--models haiku,sonnet] [--runs 3]`, writing `<data>/out/<label>/*.json`; and `pick.py --data DIR --compare OLD NEW`, printing the table and the verdict.
- `questions.json`: `[{"corpus": "P1", "q": str, "style": "sentence"|"keywords", "expect": [doc id]}]`. An empty `expect` means no document answers it.

- [ ] **Step 1: Freeze the documents.** Copy `docs/` from the seven registered projects to `$EVAL/corpora/P1` to `P7`, with a one-source `.island-slices.json` in each. A project with several sources becomes one folder per source and a matching registry. Record the mapping only in `$EVAL/README.md`.

- [ ] **Step 2: Have a fresh agent write the questions.** It sees only `$EVAL/corpora`: not this repo, the design, the old questions or any search output. Ask for 80 answerable questions spread over the active documents, 40 full sentences and 40 keyword lists of 4 to 15 words such as an agent would type, plus 10 that no active document answers. At least half must avoid the words of the target's title and tags.

- [ ] **Step 3: Check the questions.** Assert that every `expect` id is an active document in its corpus and that the counts are 40, 40 and 10. Remove any question that repeats one of the earlier 101 (`/private/tmp/claude-501/s/447915739488/scratchpad/storage/questions.json`) and have it replaced. Then freeze the file: write its SHA-256 to `$EVAL/README.md`.

- [ ] **Step 4: Write `pick.py`.** It imports `memo_bank` from `--engine`, runs `fed_search_live` per question, and shows the model the complete `results`, plus `drafts` and `archive_matches` when present, keeping only `id`, `title`, `tags`, `status` and `snippet`. Ten questions per call, shuffled with seed 100 + run. The call is:

```
claude -p --model M --tools "" --strict-mcp-config --setting-sources "" --no-session-persistence --system-prompt "Answer exactly as asked."
```

Prompt text:

```
You are a coding agent. Each numbered case is independent: a question, and the documents a docs tool returned for it. For each case you may open ONE document first.
Reply with one line per case, "<case number>: <document id>", or "<case number>: NONE" if no listed document covers the question. No other text.
```

At most 6 calls at once, 120 s timeout, one output file per batch, and finished batches are skipped on a rerun. A reply without all its cases counts as failed and is asked again, never scored.

`--compare` prints, per model: average correct, correct per run, correct "NONE", and a 95% bootstrap interval of the difference resampled by document. It prints `PASS` only if all three hold: the average over both models is higher for NEW; neither model is more than 0.02 lower; correct "NONE" answers over both models are not fewer.

- [ ] **Step 5: Score today's search.**

Run: `python eval/search-pick/pick.py --engine <temporary worktree of 5f2c8dd> --data $EVAL --label old`
Expected: every batch done. Do not look at individual questions from here on; tuning on them would spoil the test.

- [ ] **Step 6: Commit** `eval/search-pick/` only: `eval: add a document-choice test for search`

---

### Task 2: The search index

**Files:**
- Create: `search_index.py`
- Modify: `pyproject.toml` (`py-modules`)
- Test: `tests/test_search_index.py`

**Interfaces:**
- Produces:

```python
class SearchUnavailable(RuntimeError): ...

@dataclass(frozen=True)
class Match:
    doc: Any          # the object passed in
    score: float      # higher is better; comparable only within one answer
    excerpt: str      # "" when only the id, title or tags match

class SearchIndex:
    def __init__(self, docs: Iterable[Any]) -> None: ...   # needs .id .title .tags .body
    def search(self, query: str, keep: Callable[[Any], bool], limit: int | None = 10) -> list[Match]: ...
```

- [ ] **Step 1: Write the failing tests.** Use a helper `D(id, body, title="", tags=())` returning a `SimpleNamespace`, and `ids(index, q)` returning the matched ids with `keep=lambda d: True`.

```python
def test_matches_word_forms():
    ix = SearchIndex([D("a", "The service is deployed nightly."), D("b", "Billing rules.")])
    assert ids(ix, "deploy") == ["a"]
    assert ix.search("deploy", ALL)[0].excerpt == "The service is deployed nightly."

def test_non_latin_and_decomposed_text():
    ix = SearchIndex([D("ru", "Правила оплаты заказов"), D("fr", "Les cafés ouverts")])
    assert ids(ix, "правила") == ["ru"]
    assert ids(ix, unicodedata.normalize("NFD", "cafés")) == ["fr"]

@pytest.mark.parametrize("q", ['"', 'sync AND', 'sync*', 'NEAR(sync', 'title:sync', "sync'); DROP TABLE d;--"])
def test_fts5_syntax_is_plain_text(q):
    ix = SearchIndex([D("a", "The sync job.")])
    assert ids(ix, q) == ([] if q == '"' else ["a"])

@pytest.mark.parametrize("q", ["", "   ", "?!", "_"])
def test_question_without_words_matches_nothing(q):
    assert SearchIndex([D("a", "text")]).search(q, ALL) == []

def test_very_long_question():
    q = " ".join(f"w{i}" for i in range(5000)) + " sync"
    assert ids(SearchIndex([D("a", "The sync job.")]), q) == ["a"]

def test_exact_id_comes_first():
    docs = [D("retry-policy", "Short."), D("other", "retry policy " * 20, title="Retry policy")]
    assert ids(SearchIndex(docs), " Retry-Policy ")[0] == "retry-policy"

def test_word_in_every_document_still_matches():
    assert set(ids(SearchIndex([D("a", "rule one"), D("b", "rule two")]), "rule")) == {"a", "b"}

def test_excerpt_covers_different_words_with_section_names():
    body = "# T\n\n## Schedule\nThe import runs hourly.\nThe import is fast.\n\n## Overlap\nA lock stops a second run.\n"
    [m] = SearchIndex([D("a", body)]).search("import lock", ALL)
    assert m.excerpt == "Schedule: The import runs hourly. … Overlap: A lock stops a second run."

def test_long_line_is_cut_around_the_match():
    [m] = SearchIndex([D("a", "x " * 400 + "needle " + "y " * 400)]).search("needle", ALL)
    assert "needle" in m.excerpt and len(m.excerpt) <= 200

def test_keep_filters_before_the_limit():
    docs = [D(f"d{i:02}", "sync") for i in range(20)]
    assert len(SearchIndex(docs).search("sync", lambda d: d.id >= "d15", limit=10)) == 5

def test_no_documents():
    assert SearchIndex([]).search("sync", ALL) == []

def test_missing_fts5_is_a_clear_error(monkeypatch):
    # monkeypatch search_index.sqlite3.connect to return a connection whose execute()
    # raises sqlite3.OperationalError("no such module: fts5")
    with pytest.raises(SearchUnavailable, match="FTS5"):
        SearchIndex([D("a", "text")])
```

- [ ] **Step 2: Run** `pytest tests/test_search_index.py`. Expected: import error, no module `search_index`.

- [ ] **Step 3: Implement `SearchIndex`.** Table `d` has one row per document (`id, title, tags, body`). Table `l` has one row per non-empty line (`text`), inserted document by document, with each document's rowid range and each line's section kept in Python. A line starting `## ` begins its section and belongs to it. Query words: NFC-normalise, lower-case, `\w+`, unique in order, each in double quotes, joined with ` OR `. Sort by: exact id first (query stripped and lower-cased equals the id lower-cased), then score descending, then id, then input order. `score` is `-bm25(...)`.

Excerpt, for each returned document only:

```
weight(word) = ln((N - n + 0.5) / (n + 0.5) + 1)     N = all documents, n = documents matching the word
left = all query words
repeat up to 3 times:
    pick the line with the largest sum of weights of the words in left that it matches; earliest line on a tie
    stop if that sum is 0
    add "<section>: <line>", or just the line when it is before the first section; remove its words from left
```

Look up lines word by word with the same FTS5 table, limited to the document's rowid range, so word forms match and large projects stay fast. A line over 200 characters is cut to a 200-character window containing the first match, found with FTS5 `highlight()`; the section name counts towards the 200.

- [ ] **Step 4: Run** `pytest tests/test_search_index.py`. Expected: all pass.

- [ ] **Step 5: Commit** `feat(search): add an in-memory FTS5 index with excerpts`

---

### Task 3: Every ranked tool uses the index

**Files:**
- Modify: `memo_bank.py`: `Corpus`, `Federation`, `tool_search_live`, `tool_search_archive`, `_compose_candidates`, `_assemble`, `fed_search_live`, `search_live_reranked`, `fed_search_archive`, `fed_compose_context`
- Test: `tests/test_memo_bank.py`, `tests/test_rerank.py`

**Interfaces:**
- Consumes: `SearchIndex`, `Match` from Task 2.
- Produces: `Corpus.index() -> SearchIndex` and `Federation.index() -> SearchIndex`, built on first use over every loaded document of every source; and `_summary(m: Match) -> dict`, which is `to_summary()` plus `score` and `snippet`. Signatures of the tools do not change.

- [ ] **Step 1: Write the failing tests.**

```python
def test_search_sees_an_edit_after_reload(tmp_path):
    doc = write_rule(tmp_path, "main", "alpha")
    fed = mb.load_federation([mb.SliceRef("main", tmp_path)])
    assert mb.fed_search_live(fed, "zebra")["results"] == []
    doc.write_text(doc.read_text() + "\nThe zebra rule.\n")
    fed.reload_if_stale()
    assert [h["id"] for h in mb.fed_search_live(fed, "zebra")["results"]] == ["alpha"]

def test_direct_mode_sees_an_edit_after_reload(tmp_path): ...  # the same through load_corpus and tool_search_live

def test_same_id_in_two_sources_returns_both(tmp_path):
    write_rule(tmp_path / "a", "a", "shared-id"); write_rule(tmp_path / "b", "b", "shared-id")
    fed = mb.load_federation([mb.SliceRef("a", tmp_path / "a"), mb.SliceRef("b", tmp_path / "b")])
    hits = mb.fed_search_live(fed, "shared-id")["results"]
    assert {h["corpus"] for h in hits} == {"a", "b"}
    assert all(h["corpus"] + " / shared-id" in h["snippet"] for h in hits)

def test_lost_source_leaves_the_results(tmp_path):
    # as above with ids "one" and "two"; search "contract", delete source b, reload, search again
    # expect ids ["one"] and partial is True

def test_search_returns_at_most_ten_over_all_sources(tmp_path): ...  # 8 rules in each of two sources; "contract" returns 10

def test_archive_feature_filter_applies_before_the_limit(tmp_path): ...  # 12 archive entries match, only the lowest ranked has the feature in its id; it is returned

def test_compose_context_finds_word_forms(island):
    r = mb.fed_compose_context(_fed(island), question="fooing")
    assert r["sections"][0]["id"] == "widget-rules"

def test_file_lookup_works_without_fts5(monkeypatch, island):
    # SearchIndex raises SearchUnavailable; fed_resolve_path still answers, fed_search_live raises
```

In `tests/test_rerank.py`:

```python
def test_exact_id_stays_first_when_reranked(island):
    rec = Recorder({"Broad Src": 0.95, "Widget Rules": 0.4})
    out = mb.search_live_reranked(_fed(island), rerank.Reranker(score_fn=rec), "widget-rules")
    assert out["results"][0]["id"] == "widget-rules"
```

- [ ] **Step 2: Run** `pytest tests/test_memo_bank.py tests/test_rerank.py`. Expected: the new tests fail, at least word forms and the ten-result limit; the old ones pass.

- [ ] **Step 3: Add `index()`** to both classes as a cached field (`repr=False, compare=False`), cleared inside `reload_if_stale` whenever it reports a change.

- [ ] **Step 4: Switch the tools.** Filters (`subproject`, `kind`, `feature`, active, archive) go into `keep`. `limit=10` applies to the whole answer, not to each source. In `search_live_reranked`: `keep` also excludes shared sources; the shortlist is filled up with active documents that did not match, ordered by subproject and id, with score 0.0 and an empty snippet; an exact id is moved to the front after reranking. In `_assemble`, choose the section sharing the most words with the question, the first on a tie, which is what the old scorer did.

- [ ] **Step 5: Delete** `_lexical_score`, `_scored_docs`, `_rank_key`, `_hit` and `_search`. Run `grep -rnE "_lexical_score|_scored_docs|_rank_key|_hit\(|_search\(" --include='*.py' .`. Expected: no output.

- [ ] **Step 6: Run** `pytest`. Expected: everything passes.

- [ ] **Step 7: Commit** `feat(search): rank every search with FTS5`

---

### Task 4: Say when drafts or archive documents match

**Files:**
- Modify: `memo_bank.py`: `tool_search_live`, `fed_search_live`, `search_live_reranked`, `_compose_candidates`
- Test: `tests/test_memo_bank.py`, `tests/test_rerank.py`

**Interfaces:**
- Produces: `archive_matches: int` in every `docs.search_live` answer: archive documents, after the same `subproject` filter, whose score is at least that of the last entry in `results`, or every matching archive document when `results` is empty. The `kind` filter does not apply to it. An exact id search is compared on scores like any other.
- Produces: `drafts: list[dict]` in every `docs.search_live` answer, empty when none match. Each entry is `_summary(m)` plus `"note": "draft: not approved, not a rule"`. Direct mode now returns `{"results": [...], "drafts": [...], "archive_matches": n}` instead of a bare list, the shape reranked direct mode already has.

- [ ] **Step 1: Write the failing tests.**

```python
def test_matching_drafts_are_listed_apart(tmp_path):
    write_rule(tmp_path, "main", "live-one"); write_rule(tmp_path, "main", "idea", status="draft")
    fed = mb.load_federation([mb.SliceRef("main", tmp_path)])
    out = mb.fed_search_live(fed, "contract")
    assert [h["id"] for h in out["results"]] == ["live-one"]
    assert [(d["id"], d["status"], d["note"]) for d in out["drafts"]] == [
        ("idea", "draft", "draft: not approved, not a rule")]
    assert mb.fed_search_live(fed, "nonsenseword")["drafts"] == []

@pytest.mark.parametrize("status", ["deprecated", "superseded"])
def test_only_drafts_are_listed_as_drafts(tmp_path, status): ...      # drafts == []

def test_at_most_three_drafts(tmp_path): ...                         # five match, three returned
def test_draft_filters_follow_the_search(tmp_path): ...              # kind and subproject apply to drafts too
def test_direct_mode_returns_results_and_drafts(tmp_path): ...       # set(out) == {"results", "drafts", "archive_matches"}

# tests/test_rerank.py
def test_drafts_are_listed_but_never_sent(tmp_path):
    # one active and one draft document; reranked search lists the draft in "drafts",
    # and no card in rec.cards has the draft's title
```

Also for the archive count, using the `island` fixture and small temporary projects:

```python
def test_archive_matches_are_counted(island):
    out = mb.fed_search_live(_fed(island), "legacy regression")       # words only the archive has
    assert out["results"] == [] and out["archive_matches"] == 1
    assert mb.fed_search_live(_fed(island), "nonsenseword")["archive_matches"] == 0

def test_weak_archive_matches_are_not_counted(tmp_path): ...
    # an active document matches both query words, an archive document only the more common one: 0
```

- [ ] **Step 2: Run them.** Expected: `KeyError: 'drafts'` or `KeyError: 'archive_matches'`.
- [ ] **Step 3: Implement.** A draft is a spec or state document with `indexed: true` and `status: draft`.
- [ ] **Step 4: Run** `pytest`. Expected: everything passes, including the existing `test_only_active_governs`.
- [ ] **Step 5: Commit** `feat(search): list matching drafts and count archive matches`

---

### Task 5: Tell agents and people how search works now

**Files:**
- Modify: `memo_bank.py` (descriptions of `docs.search_live`, `docs.search_archive`, `RERANKED_SEARCH_DESCRIPTION`, module docstring), `skills/memo-bank-query/SKILL.md`, `README.md`, `CHANGELOG.md`
- Test: `tests/test_memo_bank.py`

- [ ] **Step 1: Write the failing test.**

```python
def test_search_description_explains_drafts_and_word_forms():
    text = next(t.description for t in mb.TOOLS if t.name == "docs.search_live")
    assert "drafts" in text and "not rules" in text and "word forms" in text and "synonyms" in text
    assert "archive_matches" in text
    assert "drafts" in mb.RERANKED_SEARCH_DESCRIPTION and "archive_matches" in mb.RERANKED_SEARCH_DESCRIPTION
```

- [ ] **Step 2: Run it.** Expected: FAIL.
- [ ] **Step 3: Update the texts.** Each must say: ranked by words, no embeddings; word forms match in English ("deploy" finds "deployed") but "auth" still does not find "authentication", so adding synonyms still helps; `snippet` holds up to three matching lines with section names; `drafts` are not rules, so tell the user one exists instead of following it. In `README.md`, replace the two examples quoting scores 3.0 and 32.0: scores can no longer be compared between searches.
Also: `archive_matches` above zero means `docs.search_archive` has something on the topic.
- [ ] **Step 4: Add an `Unreleased` section** at the top of `CHANGELOG.md`: FTS5 ranking, three-line excerpts, exact id first, `drafts`, ten results over all sources instead of ten per source, and the new direct-mode answer shape.
- [ ] **Step 5: Run** `pytest` and `grep -rn "32\.0\|bag-of-words" README.md skills memo_bank.py`. Expected: tests pass, no output from grep.
- [ ] **Step 6: Commit** `docs: describe the new search`

---

### Task 6: Prove it on the new questions

**Files:**
- Modify: `eval/search-pick/README.md` (totals only)

- [ ] **Step 1: Score the new search.** Run `pick.py` with `--engine .` and `--label new`, then `--compare old new`. Expected: `PASS`.
- [ ] **Step 2: Check exact ids.** For every active document in `$EVAL/corpora`, searching its id returns it first. Expected: all of them.
- [ ] **Step 3: Check speed** on 1,000 generated documents of about 8 KB, with 20 sentence questions, after the index is built. Expected: median under 150 ms. Record the build time too.
- [ ] **Step 4: Try it for real.** Start `memo_bank.py --federation` over stdio on one `$EVAL` corpus that has drafts, using a small client in the scratch folder modelled on `mcp_smoke.py` (that script has a fixed registry path). Search once for an active document and once for a draft, and read the answers an agent would get.
- [ ] **Step 5: Write the totals** to `eval/search-pick/README.md`, including anything that got worse, and commit: `eval: record the search result`
- [ ] **Step 6: If the verdict is not `PASS`,** stop and report the numbers to the owner. Do not adjust the search against these questions.
