"""The FTS5 index behind every ranked search: matching, order and excerpts."""
from __future__ import annotations

import sqlite3
import subprocess
import sys
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import search_index  # noqa: E402
from search_index import SearchIndex, SearchUnavailable  # noqa: E402


def D(id, body, title="", tags=()):
    return SimpleNamespace(id=id, title=title, tags=list(tags), body=body)


def ALL(doc):
    return True


def ids(index, query):
    return [m.doc.id for m in index.search(query, ALL)]


# ---------- matching ----------

def test_matches_word_forms():
    ix = SearchIndex([D("a", "The service is deployed nightly."), D("b", "Billing rules.")])
    assert ids(ix, "deploy") == ["a"]
    assert ix.search("deploy", ALL)[0].excerpt == "The service is deployed nightly."


def test_matches_text_in_any_alphabet():
    assert ids(SearchIndex([D("ru", "Правила оплаты заказов")]), "правила") == ["ru"]


def test_matches_accents_typed_in_decomposed_form():
    ix = SearchIndex([D("fr", "Les cafés ouverts")])
    assert ids(ix, unicodedata.normalize("NFD", "cafés")) == ["fr"]


@pytest.mark.parametrize("word", ["новый", "tiếng", "한국어", "Ἀθῆναι"])
@pytest.mark.parametrize("field", ["body", "title", "tags"])
def test_matches_documents_saved_in_decomposed_form(field, word):
    saved = unicodedata.normalize("NFD", word)
    doc = D("a", saved if field == "body" else "Other text.",
            title=saved if field == "title" else "", tags=[saved] if field == "tags" else [])
    assert ids(SearchIndex([doc]), word) == ["a"]


def test_identifier_matches_the_same_words_in_prose():
    ix = SearchIndex([D("pay", "A payment attempt has a timeout.")])
    assert ids(ix, "PAYMENT_ATTEMPT_TIMEOUT") == ["pay"]


def test_document_with_the_identifier_itself_comes_first():
    docs = [D("a-prose", "A payment attempt has a timeout."),
            D("b-exact", "Set PAYMENT_ATTEMPT_TIMEOUT here."),
            D("c-other", "A payment is final.")]
    assert ids(SearchIndex(docs), "PAYMENT_ATTEMPT_TIMEOUT")[0] == "b-exact"


@pytest.mark.parametrize("field", ["id", "title", "tags"])
def test_matches_outside_the_body_have_an_empty_excerpt(field):
    doc = D("retry" if field == "id" else "a", "Something else.",
            title="Retry" if field == "title" else "", tags=["retry"] if field == "tags" else [])
    [m] = SearchIndex([doc]).search("retry", ALL)
    assert m.excerpt == ""


@pytest.mark.parametrize("query", ['sync AND', 'sync*', 'NEAR(sync', 'title:sync', '"sync',
                                   "sync'); DROP TABLE d;--"])
def test_fts5_syntax_is_plain_text(query):
    assert ids(SearchIndex([D("a", "The sync job.")]), query) == ["a"]


@pytest.mark.parametrize("query", ["", "   ", "?!", "_", '"'])
def test_question_without_words_matches_nothing(query):
    assert SearchIndex([D("a", "some text")]).search(query, ALL) == []


def test_very_long_question():
    query = " ".join(f"w{i}" for i in range(5000)) + " sync"
    assert ids(SearchIndex([D("a", "The sync job.")]), query) == ["a"]


def test_no_documents():
    assert SearchIndex([]).search("sync", ALL) == []


# ---------- order ----------

def test_exact_id_comes_first():
    docs = [D("retry-policy", "Short."), D("other", "retry policy " * 20, title="Retry policy")]
    assert ids(SearchIndex(docs), " Retry-Policy ")[0] == "retry-policy"


def test_rare_words_count_more():
    docs = [D(f"d{i}", "import job") for i in range(8)] + [D("rare", "quota job")]
    assert ids(SearchIndex(docs), "import quota")[0] == "rare"


def test_word_in_every_document_still_matches():
    assert set(ids(SearchIndex([D("a", "rule one"), D("b", "rule two")]), "rule")) == {"a", "b"}


def test_score_is_higher_for_better_matches():
    scores = [m.score for m in SearchIndex(
        [D("a", "sync quota"), D("b", "sync"), D("c", "other")]).search("sync quota", ALL)]
    assert len(scores) == 2 and scores[0] > scores[1] > 0


def test_keep_filters_before_the_limit():
    docs = [D(f"d{i:02}", "sync") for i in range(20)]
    assert len(SearchIndex(docs).search("sync", lambda d: d.id >= "d15", limit=10)) == 5


def test_limit():
    ix = SearchIndex([D(f"d{i:02}", "sync") for i in range(20)])
    assert len(ix.search("sync", ALL)) == 10 and len(ix.search("sync", ALL, limit=None)) == 20


def test_same_id_twice_keeps_both_documents_apart():
    found = SearchIndex([D("x", "sync one"), D("x", "sync two")]).search("sync", ALL)
    assert {(m.doc.body, m.excerpt) for m in found} == {("sync one",) * 2, ("sync two",) * 2}


# ---------- excerpts ----------

def test_excerpt_covers_different_words_with_section_names():
    body = ("# T\n\n## Schedule\nThe import runs hourly.\nThe import is fast.\n\n"
            "## Overlap\nA lock stops a second run.\n")
    [m] = SearchIndex([D("a", body)]).search("import lock", ALL)
    assert m.excerpt == "Schedule: The import runs hourly. … Overlap: A lock stops a second run."


def test_excerpt_prefers_the_line_with_the_rare_word():
    docs = [D("a", "The job starts.\nThe quota resets.")] + [D(f"d{i}", "The job.") for i in range(5)]
    m = next(m for m in SearchIndex(docs).search("the job quota", ALL) if m.doc.id == "a")
    assert m.excerpt.startswith("The quota resets.")


def test_excerpt_has_at_most_three_lines():
    [m] = SearchIndex([D("a", "one\ntwo\nthree\nfour\nfive")]).search("one two three four five", ALL)
    assert m.excerpt == "one … two … three"


@pytest.mark.parametrize("prefix", ["", "## A section with a name\n"])
def test_long_line_is_cut_around_the_match(prefix):
    [m] = SearchIndex([D("a", prefix + "x " * 400 + "needle " + "y " * 400)]).search("needle", ALL)
    assert "needle" in m.excerpt and len(m.excerpt) <= 200


def test_long_line_is_cut_around_the_rarest_word():
    body = "The import runs every hour. " + "It keeps the state of the job. " * 12 + "The quota resets at two."
    docs = [D("a", body)] + [D(f"d{i}", "The import job.") for i in range(5)]
    m = next(m for m in SearchIndex(docs).search("when does the quota reset", ALL) if m.doc.id == "a")
    assert "quota resets at two" in m.excerpt
    assert len(m.excerpt) <= 200


def test_matching_heading_is_shown_once():
    [m] = SearchIndex([D("a", "## Overlap\nOther text.")]).search("overlap", ALL)
    assert m.excerpt == "Overlap"


# ---------- threads ----------

def test_can_be_used_from_several_threads():
    ix = SearchIndex([D(f"d{i:02}", f"sync job w{i}") for i in range(20)])
    with ThreadPoolExecutor(8) as pool:
        found = list(pool.map(lambda i: ids(ix, f"w{i}"), list(range(20)) * 10))
    assert found == [[f"d{i:02}"] for i in range(20)] * 10


# ---------- FTS5 missing ----------

def test_missing_fts5_is_a_clear_error(monkeypatch):
    class NoFts5:
        def execute(self, sql, *args):
            raise sqlite3.OperationalError("no such module: fts5")
    monkeypatch.setattr(search_index.sqlite3, "connect", lambda *a, **k: NoFts5())
    with pytest.raises(SearchUnavailable, match="FTS5"):
        SearchIndex([D("a", "text")])


# ---------- counting ----------

def test_count_with_and_without_a_lowest_score():
    ix = SearchIndex([D("a", "sync quota"), D("b", "sync"), D("c", "sync"), D("d", "other")])
    best = ix.search("sync quota", ALL)[0].score
    assert ix.count("sync quota", ALL) == 3
    assert ix.count("sync quota", ALL, at_least=best) == 1
    assert ix.count("sync quota", lambda d: d.id != "a", at_least=best) == 0
    assert ix.count("?!", ALL) == 0


def test_python_without_sqlite_loses_only_search():
    code = ("import sys; sys.modules['sqlite3'] = None\n"
            "import memo_bank, search_index\n"
            "try: search_index.SearchIndex([])\n"
            "except search_index.SearchUnavailable as e: print(e)\n")
    root = Path(__file__).resolve().parents[1]
    done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "SQLite" in done.stdout
