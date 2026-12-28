# Better search with SQLite FTS5: design

Issue: kmitin/memo-bank#7 · Branch: `feat/better-search` · Date: 2026-12-28 · Status: approved by the owner, 2026-12-28

## Why

An agent that searches gets up to ten results and has to choose one. Today each result shows the
first line that contains any word of the question, often "the". The agent then opens the wrong
document, or decides that nothing applies.

The goal is that an agent opens the right document more often, and knows when search is hiding something.

## What changes for the agent

```
docs.search_live("import still running when the next one starts")

results          active specs and state docs, best first, as today
  snippet        up to three matching lines, each with its section name
drafts           up to three matching drafts: "not approved, not a rule"
archive_matches  how many archive documents match well; docs.search_archive shows them
```

1. **Ranking uses SQLite FTS5 and its built-in BM25.** Rare words count more, long documents get no
   advantage, and "deploy" also matches "deployed". Words in any alphabet are searched. Today only
   `a-z` and `0-9` are.
2. **An exact document id always comes first.**
3. **Better excerpts.** The three lines are chosen to cover as many different words of the question
   as possible.
4. **Drafts are no longer hidden silently.** Today a project with 2 active docs and 13 drafts
   answers as if the drafts did not exist.

5. **Search says when the archive has something.** `archive_matches` counts the archive documents
   that match at least as well as the last result shown. With no results, it counts every match.
   (Added 2026-12-28 after the file survey, approved by the owner.)

`docs.search_archive` gets the same ranking and excerpts.

## Approaches considered

| approach | trade-off | decision |
|---|---|---|
| Keep today's ranking, improve excerpts only | smallest change; same result as FTS5 for Haiku, about 4 points lower for Sonnet | not chosen |
| BM25 in our own Python | no engine, but exact words only, and our own code to maintain | not chosen |
| **SQLite FTS5 + BM25** | built into Python's SQLite, matches word forms, handles large projects | **owner's choice, 2026-12-28** |

## How it works

- **New file `search_index.py`** with one class: built from a list of documents, it answers a query
  with document, score and excerpt. Only this file knows about SQLite.
- **Two FTS5 tables in memory:** one row per document (id, title, tags, body; weights 1, 3, 2, 1), and
  one row per line with its section. Both use `porter unicode61 remove_diacritics 2`, so the excerpt
  picker finds the same word forms as the ranking.
- **All loaded documents go into one index**, whatever their status, and are filtered afterwards. In a
  project with five active docs almost every word looks common; drafts and archive give the scoring
  more to compare with.
- **One index covers all sources of a server.** Scores from separate indexes cannot be compared.
- **Built at the first search, rebuilt when a source changes**, using the change check that exists today.
- **The SQLite database lives in memory, one per server process.** Measured on real Markdown files (the last row is the same 1,017 files three times):

  | files | build, once per session | open a saved file instead | one search | size of the index |
  |---|---|---|---|---|
  | 48 | 22 ms | 0.2 ms | 0.3 ms | 3 MB |
  | 1,017 | 0.6 s | 0.3 ms | 4 ms | 47 MB |
  | 3,051 | 2.1 s | 0.4 ms | 11 ms | 139 MB |

  A saved file would save at most that build time. In return it needs a place to live, protection
  when several agents write at once, and a rebuild whenever a document changes. It is not worth it yet.
- **Question text is always quoted** before it reaches FTS5, so `AND`, `*` or `"` in a question is
  plain text.
- **`score` changes scale.** Higher is still better. It is only comparable within one answer.

## Safety rules

- Drafts never appear in `results`, `docs.resolve_path`, `docs.compose_context`,
  coverage or drift.
- Drafts are never sent to the optional online reranker. Shared rules stay
  excluded from it, as now.
- Search works without a network connection and writes no files.

## Evidence so far

Two models chose which document to open for 101 questions with a known answer, three runs each. "New"
is a prototype of this design.

| | today | new | difference, 95% interval |
|---|---|---|---|
| Haiku opens the right document | 88% | 93% | +6 points, 0 to +12 |
| Sonnet opens the right document | 91% | 97% | +5 points, -1 to +12 |
| Right document ranked first | 53% | 63% | |
| Exact id comes first | 56 of 63 | 63 of 63 | |
| Average size of an answer, characters | 2,400 | 4,300 | |

- Most of the gain comes from the excerpts. Changing only the ranking moved neither model.
- **The questions were used while designing this**, so they cannot prove it.

## Done when

- [ ] On at least 60 **new** questions, half full sentences and half keyword lists, averaged over
      three runs, the right document is opened more often than today over both models together, and
      neither model gets worse by more than 2 points. The questions are written before the code by an
      agent that sees only the documents, and stay private.
- [ ] The models still answer "none" when no document applies, as often as today.
- [ ] Every exact id search returns that document first.
- [ ] Tests cover: word forms, non-Latin text, FTS5 symbols in a question, an empty question, words
      present in every document, drafts, archive, several sources, an edited file, and each safety rule.
- [ ] With 1,000 documents, a search takes under 150 ms once the index is built.

## Not included

- Documents outside `docs/`, and documents in `docs/` without a header. A separate survey is looking at
  which files memo-bank should see. This design works the same however that is decided.
- An index saved on disk. Look again when building takes more than 2 seconds, at about 3,000 files.
- Ranking one project above another. It is decided with the shared rules, which come next.
- A `description` field, vector search, spelling correction, translation.
- Which section `docs.compose_context` picks. It gets the new document order only.

## Left to the builder

- Trimming long lines around the matching words, not from the start of the line.
- What to do if a Python has no FTS5. Every Python on the owner's machine has it. Suggested: a clear
  error from the search tools only, with file lookup still working.
- The wording of the tool description and the `memo-bank-query` skill, which must explain `drafts`.

## Order of work

This branch starts from the 0.5.0 commit, which is not on GitHub yet. Finish kmitin/memo-bank#2 before
pushing this branch, because pushing it would publish that commit too.
