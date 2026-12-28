"""Search as the tools serve it: scope, limits, reloads, and what an answer says
about drafts and the archive. The index itself is covered in test_search_index.py."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import memo_bank as mb  # noqa: E402
from conftest import write_rule  # noqa: E402
from search_index import SearchUnavailable  # noqa: E402
from test_memo_bank import _build_island, _fed  # noqa: E402


@pytest.fixture(scope="module")
def island(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("island")
    _build_island(root)
    return root


def _ids(hits):
    return [h["id"] for h in hits]


def test_search_sees_an_edit_after_reload(tmp_path):
    doc = write_rule(tmp_path, "main", "alpha")
    fed = mb.load_federation([mb.SliceRef("main", tmp_path)])
    assert mb.fed_search_live(fed, "zebra")["results"] == []
    doc.write_text(doc.read_text() + "\nThe zebra rule.\n")
    fed.reload_if_stale()
    assert _ids(mb.fed_search_live(fed, "zebra")["results"]) == ["alpha"]


def test_direct_mode_sees_an_edit_after_reload(tmp_path):
    doc = write_rule(tmp_path, "main", "alpha")
    corpus = mb.load_corpus([("main", tmp_path)])
    assert mb.tool_search_live(corpus, "zebra") == []
    doc.write_text(doc.read_text() + "\nThe zebra rule.\n")
    corpus.reload_if_stale()
    assert _ids(mb.tool_search_live(corpus, "zebra")) == ["alpha"]


def test_same_id_in_two_sources_returns_both(tmp_path):
    write_rule(tmp_path / "a", "a", "shared-id")
    write_rule(tmp_path / "b", "b", "shared-id")
    fed = mb.load_federation([mb.SliceRef("a", tmp_path / "a"), mb.SliceRef("b", tmp_path / "b")])
    hits = mb.fed_search_live(fed, "shared-id")["results"]
    assert {h["corpus"] for h in hits} == {"a", "b"}
    assert all(h["corpus"] + " / shared-id" in h["snippet"] for h in hits)


def test_lost_source_leaves_the_results(tmp_path):
    write_rule(tmp_path / "a", "a", "one")
    write_rule(tmp_path / "b", "b", "two")
    fed = mb.load_federation([mb.SliceRef("a", tmp_path / "a"), mb.SliceRef("b", tmp_path / "b")])
    assert set(_ids(mb.fed_search_live(fed, "contract")["results"])) == {"one", "two"}
    shutil.rmtree(tmp_path / "b")
    fed.reload_if_stale()
    out = mb.fed_search_live(fed, "contract")
    assert _ids(out["results"]) == ["one"] and out["partial"] is True


def test_search_returns_at_most_ten_over_all_sources(tmp_path):
    for source in ("a", "b"):
        for i in range(8):
            write_rule(tmp_path / source, source, f"{source}{i}")
    fed = mb.load_federation([mb.SliceRef("a", tmp_path / "a"), mb.SliceRef("b", tmp_path / "b")])
    assert len(mb.fed_search_live(fed, "contract")["results"]) == 10


def test_archive_feature_filter_applies_before_the_limit(tmp_path):
    for i in range(12):
        name = "billing-story" if i == 11 else f"entry{i:02}"
        doc = write_rule(tmp_path, "main", name)
        extra = "filler " * 200 if i == 11 else "retry retry retry"
        doc.write_text(doc.read_text().replace("kind: spec", "kind: archive") + f"\nretry {extra}\n")
    corpus = mb.load_corpus([("main", tmp_path)])
    assert "billing-story" not in _ids(mb.tool_search_archive(corpus, "retry"))
    assert _ids(mb.tool_search_archive(corpus, "retry", feature="Billing")) == ["billing-story"]


def test_compose_context_finds_word_forms(island):
    r = mb.fed_compose_context(_fed(island), question="fooing")
    assert r["sections"][0]["id"] == "widget-rules"


def test_file_lookup_works_without_fts5(monkeypatch, island):
    def unavailable(docs):
        raise SearchUnavailable("no FTS5")
    monkeypatch.setattr(mb, "SearchIndex", unavailable, raising=False)
    fed = _fed(island)
    assert mb.fed_resolve_path(fed, "src/widget/a.py")["slice_status"]
    with pytest.raises(SearchUnavailable):
        mb.fed_search_live(fed, "widget")
