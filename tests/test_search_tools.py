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
    assert mb.tool_search_live(corpus, "zebra")["results"] == []
    doc.write_text(doc.read_text() + "\nThe zebra rule.\n")
    corpus.reload_if_stale()
    assert _ids(mb.tool_search_live(corpus, "zebra")["results"]) == ["alpha"]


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


# ---------- drafts and the archive ----------

def _one_source(root):
    return mb.load_federation([mb.SliceRef("main", root)])


def _write_archive(root, name, text):
    doc = write_rule(root, "main", name)
    doc.write_text(doc.read_text().replace("kind: spec", "kind: archive") + f"\n{text}\n")


def test_matching_drafts_are_listed_apart(tmp_path):
    write_rule(tmp_path, "main", "live-one")
    write_rule(tmp_path, "main", "idea", status="draft")
    out = mb.fed_search_live(_one_source(tmp_path), "contract")
    assert _ids(out["results"]) == ["live-one"]
    assert [(d["id"], d["status"], d["note"]) for d in out["drafts"]] == [
        ("idea", "draft", "draft: not approved, not a rule")]


def test_no_matching_drafts_is_an_empty_list(tmp_path):
    write_rule(tmp_path, "main", "idea", status="draft")
    assert mb.fed_search_live(_one_source(tmp_path), "nonsenseword")["drafts"] == []


@pytest.mark.parametrize("status", ["deprecated", "superseded"])
def test_only_drafts_are_listed_as_drafts(tmp_path, status):
    write_rule(tmp_path, "main", "old", status=status)
    assert mb.fed_search_live(_one_source(tmp_path), "contract")["drafts"] == []


def test_at_most_three_drafts(tmp_path):
    for i in range(5):
        write_rule(tmp_path, "main", f"idea{i}", status="draft")
    assert len(mb.fed_search_live(_one_source(tmp_path), "contract")["drafts"]) == 3


def test_draft_filters_follow_the_search(tmp_path):
    write_rule(tmp_path, "one", "idea-one", status="draft")
    write_rule(tmp_path, "two", "idea-two", status="draft")
    fed = _one_source(tmp_path)
    assert _ids(mb.fed_search_live(fed, "contract", subproject="two")["drafts"]) == ["idea-two"]
    assert mb.fed_search_live(fed, "contract", kind="state")["drafts"] == []


def test_direct_mode_answers_in_the_same_shape(tmp_path):
    write_rule(tmp_path, "main", "live-one")
    write_rule(tmp_path, "main", "idea", status="draft")
    out = mb.tool_search_live(mb.load_corpus([("main", tmp_path)]), "contract")
    assert set(out) == {"results", "drafts", "archive_matches"}
    assert _ids(out["results"]) == ["live-one"] and _ids(out["drafts"]) == ["idea"]


def test_archive_matches_are_counted_when_nothing_live_matches(island):
    out = mb.fed_search_live(_fed(island), "legacy regression")
    assert out["results"] == [] and out["archive_matches"] == 1
    assert mb.fed_search_live(_fed(island), "nonsenseword")["archive_matches"] == 0


def test_only_archive_matches_as_good_as_the_results_are_counted(tmp_path):
    live = write_rule(tmp_path, "main", "live-one")
    live.write_text(live.read_text() + "\nThe retry quota.\n")
    _write_archive(tmp_path, "weak", "The retry.")
    fed = _one_source(tmp_path)
    assert mb.fed_search_live(fed, "retry quota")["archive_matches"] == 0
    _write_archive(tmp_path, "strong", "retry quota retry quota")
    fed.reload_if_stale()
    assert mb.fed_search_live(fed, "retry quota")["archive_matches"] == 1


def test_archive_count_follows_subproject_but_not_kind(island):
    fed = _fed(island)
    assert mb.fed_search_live(fed, "legacy", subproject="other")["archive_matches"] == 0
    assert mb.fed_search_live(fed, "legacy", kind="spec")["archive_matches"] == 1


# ---------- what agents are told ----------

def test_search_description_explains_drafts_and_word_forms():
    text = next(t.description for t in mb.TOOLS if t.name == "docs.search_live")
    for phrase in ("drafts", "not rules", "word forms", "synonyms", "archive_matches"):
        assert phrase in text
    for phrase in ("drafts", "not rules", "archive_matches"):
        assert phrase in mb.RERANKED_SEARCH_DESCRIPTION
