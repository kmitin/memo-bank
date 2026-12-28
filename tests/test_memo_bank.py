"""Engine-generic memo-bank tests — exercise the tool surface against a
SYNTHETIC corpus built in a tmp dir, so they pass in ANY project. These are the
shippable engine tests: when adopting the memo-bank elsewhere, copy this file
(it has no project coupling). Project-specific corpus assertions live in a
separate `test_corpus_<project>.py` that is NOT part of the engine.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import memo_bank as mb  # noqa: E402


def _write(specs_dir: Path, doc_id: str, *, kind: str, applies_to: list[str],
           tags: list[str], body: str, indexed: bool = True) -> None:
    specs_dir.mkdir(parents=True, exist_ok=True)
    at = "[]" if not applies_to else "\n" + "".join(f"  - {g}\n" for g in applies_to).rstrip("\n")
    tg = "".join(f"  - {t}\n" for t in tags).rstrip("\n")
    (specs_dir / f"{doc_id}.md").write_text(
        f"---\nid: {doc_id}\nkind: {kind}\nsubproject: umbrella\n"
        f"title: {doc_id.replace('-', ' ').title()}\nowner: t\nstatus: active\n"
        f"last_reviewed: 2026-06-18\napplies_to: {at}\ntags:\n{tg}\n"
        f"related: []\nindexed: {str(indexed).lower()}\n---\n{body}\n")


def _build_island(root: Path) -> Path:
    """A 3-doc synthetic corpus: a narrow spec (with sections), a broad spec,
    and an archive entry. Returns the registry path."""
    specs = root / "docs" / "specs"
    archive = root / "docs" / "archive"
    _write(specs, "widget-rules", kind="spec", applies_to=["src/widget/**"],
           tags=["widget", "ui"],
           body="# Widget rules\n\n## Rule\nWidgets must foo before bar.\n\n"
                "## Invariants\nNever bar without foo.\n")
    _write(specs, "broad-src", kind="spec", applies_to=["src/**"],
           tags=["broad"], body="# Broad\n\n## Rule\nAll source is broad.\n")
    _write(archive, "old-widget", kind="archive", applies_to=[],
           tags=["widget", "history"], indexed=False,
           body="# Old widget\nWe used to baz; widget regression legacy.\n")
    reg = root / ".island-slices.json"
    reg.write_text('{"island":"t","version":1,"slices":[{"name":"main","root":"."}]}')
    return reg


@pytest.fixture(scope="module")
def island(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("island")
    _build_island(root)
    return root


def _corpus(island: Path) -> mb.Corpus:
    return mb.load_corpus([("main", island)])


def _fed(island: Path) -> mb.Federation:
    return mb.load_federation(mb.parse_registry(island / ".island-slices.json"))


# ---------- list ----------

def test_list_excludes_archive_by_default(island):
    kinds = {e["kind"] for e in mb.tool_list(_corpus(island))}
    assert "archive" not in kinds and "spec" in kinds


def test_list_includes_archive_when_asked(island):
    ids = [e["id"] for e in mb.tool_list(_corpus(island), include_archive=True)
           if e["kind"] == "archive"]
    assert "old-widget" in ids


def test_list_returns_summaries_not_bodies(island):
    result = mb.tool_list(_corpus(island))
    assert all("body" not in e for e in result)
    for e in result:
        for required in ("id", "kind", "subproject", "title", "corpus", "path", "tags", "indexed"):
            assert required in e, f"missing {required} in {e}"


# ---------- get ----------

def test_get_returns_full_doc(island):
    r = mb.tool_get(_corpus(island), id="widget-rules")
    assert r["id"] == "widget-rules" and "body" in r and "frontmatter" in r


def test_get_returns_error_for_unknown_id(island):
    r = mb.tool_get(_corpus(island), id="does-not-exist")
    assert "error" in r and "not found" in r["error"]


# ---------- resolve_path ----------

def test_resolve_path_orders_by_specificity(island):
    ids = [e["id"] for e in mb.tool_resolve_path(_corpus(island), path="src/widget/x.ts")]
    assert ids[:2] == ["widget-rules", "broad-src"], ids


def test_resolve_path_excludes_archive(island):
    kinds = {e["kind"] for e in mb.tool_resolve_path(_corpus(island), path="src/widget/x.ts")}
    assert "archive" not in kinds


def test_glob_matches_double_star():
    assert mb._glob_matches("src/**", "src/a/b/c.ts")
    assert mb._glob_matches("src/**/auth.ts", "src/services/auth.ts")
    assert mb._glob_matches("**/*.tsx", "deeply/nested/file.tsx")
    assert not mb._glob_matches("src/**", "lib/a.ts")


# ---------- get_section (incremental rung 1) ----------

def test_get_section_returns_one_section_not_whole_doc(island):
    corpus = _corpus(island)
    r = mb.tool_get_section(corpus, id="widget-rules", section="Invariants")
    assert r["found"] is True and r["tokens"] > 0
    full = mb.tool_get(corpus, id="widget-rules")["body"]
    assert r["body"] in full and len(r["body"]) < len(full)


def test_get_section_miss_lists_available_sections(island):
    r = mb.tool_get_section(_corpus(island), id="widget-rules", section="No Such")
    assert r["found"] is False and "Invariants" in r["available_sections"]


# ---------- search (rung 3) ----------

def test_search_live_excludes_archive_returns_pointers(island):
    hits = mb.fed_search_live(_fed(island), query="widget rule foo")["results"]
    assert hits and all(h["kind"] != "archive" for h in hits)
    assert all("body" not in h and "score" in h and "snippet" in h for h in hits)
    assert [h["score"] for h in hits] == sorted((h["score"] for h in hits), reverse=True)


def test_search_archive_is_archive_only_and_distinct(island):
    fed = _fed(island)
    arch = mb.fed_search_archive(fed, query="widget regression legacy")["results"]
    assert arch and all(h["kind"] == "archive" for h in arch)
    assert "old-widget" in {h["id"] for h in arch}
    live = mb.fed_search_live(fed, query="widget regression legacy")["results"]
    assert all(h["kind"] != "archive" for h in live)


# ---------- compose_context (rung 4) ----------

def test_compose_context_assembles_under_budget(island):
    r = mb.fed_compose_context(_fed(island), path="src/widget/x.ts", budget_tokens=1200)
    assert r["mode"] == "assembled" and r["used_tokens"] <= r["budget_tokens"]
    assert "widget-rules" in [s["id"] for s in r["sections"]]
    assert all(s["body"] and s["tokens"] > 0 for s in r["sections"])


def test_compose_context_degrades_to_id_list_never_truncates(island):
    r = mb.fed_compose_context(_fed(island), path="src/widget/x.ts", budget_tokens=1)
    assert r["mode"] == "id_list" and "widget-rules" in r["candidates"]
    assert "sections" not in r


def test_compose_context_no_candidates_returns_empty_id_list(island):
    r = mb.tool_compose_context(_corpus(island), path="no/such/path.xyz")
    assert r["mode"] == "id_list" and r["candidates"] == []


# ---------- compose_context(purpose="edit") ----------

NEAR_PROBLEM = "## Problem\nCharges repeat."
NEAR_CONTRACT = "## Contract\nCharge once per order."
NEAR_RESTRICTIONS = ("## Restrictions (admissibility)\n- NEVER retry a settled charge.\n"
                     "- NEVER log the card number, even truncated.")
STYLE_RULE = "## Rule\nName things plainly."
FAR_CONTRACT = "## Contract\nEvery amount carries a currency."
FAR_RESTRICTIONS = "## Restrictions\n- NEVER add amounts in two currencies."
# (corpus, id, heading, text) in the order an edit bundle must deliver them.
API_SECTIONS = [("api", "limits", "Contract", NEAR_CONTRACT),
                ("api", "limits", "Restrictions (admissibility)", NEAR_RESTRICTIONS),
                ("api", "style", "Rule", STYLE_RULE)]
SHOP_SECTIONS = [("shop", "limits", "Contract", FAR_CONTRACT),
                 ("shop", "limits", "Restrictions", FAR_RESTRICTIONS)]


@pytest.fixture(params=["direct", "direct dispatch", "federated", "federated dispatch"])
def edit_context(request, tmp_path):
    """(compose, sections an edit bundle holds) for each way to reach the tool.

    Restrictions precede Contract in the files, and both corpora use the id
    `limits`, so neither file order nor a bare id can produce the right answer."""
    from conftest import make_registry
    registry = make_registry(tmp_path, [("shop", ".", None), ("api", "api", "shop")])
    near, far = tmp_path / "api/docs/specs", tmp_path / "docs/specs"
    _write(near, "limits", kind="spec", applies_to=["src/pay.py"], tags=["t"],
           body="\n\n".join(["# Limits", NEAR_PROBLEM, NEAR_RESTRICTIONS, NEAR_CONTRACT]))
    _write(near, "style", kind="spec", applies_to=["src/**"], tags=["t"],
           body=f"# Style\n\n{STYLE_RULE}\n\n## History\nOld.")
    _write(far, "limits", kind="spec", applies_to=["src/**"], tags=["t"],
           body="\n\n".join(["# Money", "## Problem\nMixed.", FAR_RESTRICTIONS, FAR_CONTRACT]))
    if request.param.startswith("direct"):
        ctx, tool, dispatch = (mb.load_corpus([("api", tmp_path / "api")]),
                               mb.tool_compose_context, mb.TOOL_DISPATCH)
        sections = API_SECTIONS
    else:
        ctx, tool, dispatch = (mb.load_federation(mb.parse_registry(registry)),
                               mb.fed_compose_context, mb.FED_DISPATCH)
        sections = API_SECTIONS + SHOP_SECTIONS

    def compose(**args):
        args = {"path": "src/pay.py", "slice": "api", **args}
        if request.param.endswith("dispatch"):
            return dispatch["docs.compose_context"](ctx, args)
        if request.param == "direct":
            args.pop("slice")
        return tool(ctx, **args)

    return compose, sections


def _delivered(answer):
    return [(s["corpus"], s["id"], s["section"], s["body"]) for s in answer.get("sections", [])]


def test_edit_context_nearest_contract_then_restrictions(edit_context):
    compose, sections = edit_context
    answer = compose(purpose="edit")
    assert answer["mode"] == "assembled"
    assert _delivered(answer) == sections
    assert answer["omitted_for_budget"] == []
    # A question picks sections in general mode; it must not displace the contract.
    assert _delivered(compose(purpose="edit", question="charges repeat"))[:2] == sections[:2]


def test_edit_context_tiny_budget(edit_context):
    compose, sections = edit_context
    governing = list(dict.fromkeys((c, i) for c, i, _, _ in sections))
    costs = [mb._estimate_tokens(text) for *_, text in sections]
    for budget in range(sum(costs) + 1):
        answer = compose(purpose="edit", budget_tokens=budget)
        # The longest run of whole sections that fits, in order: nothing cut, nothing skipped.
        fits = [n for n in range(len(costs) + 1) if sum(costs[:n]) <= budget][-1]
        assert _delivered(answer) == sections[:fits]
        assert [(r["corpus"], r["id"]) for r in answer["references"]] == governing
        if fits:
            assert answer["used_tokens"] == sum(costs[:fits])
            left_out = dict.fromkeys((c, i) for c, i, _, _ in sections[fits:])
            assert answer["omitted_for_budget"] == [i for _, i in left_out]
        else:
            assert answer["mode"] == "id_list"
            assert answer["candidates"] == [i for _, i in governing]
            assert "sections" not in answer


@pytest.mark.parametrize("fence", ["```", "~~~~"])
def test_edit_context_keeps_a_restriction_with_a_fenced_heading_whole(tmp_path, fence):
    restrictions = (f"## Restrictions\n- NEVER run this:\n{fence}sh\n## wipe everything\n"
                    f"```inline```\nmake wipe\n{fence}\n- NEVER skip the backup.")
    _write(tmp_path / "docs/specs", "ops", kind="spec", applies_to=["src/**"], tags=["t"],
           body=f"{restrictions}\n\n{NEAR_CONTRACT}\n\n## History\nOld.")
    answer = mb.tool_compose_context(_corpus(tmp_path), path="src/a.py", purpose="edit")
    assert [s["body"] for s in answer["sections"]] == [NEAR_CONTRACT, restrictions]


def test_edit_context_leaves_general_mode_alone(edit_context):
    compose, sections = edit_context
    default = compose()
    assert compose(purpose="general") == default
    assert _delivered(default)[:2] == [("api", "limits", "Problem", NEAR_PROBLEM),
                                       ("api", "style", "Rule", STYLE_RULE)]
    assert len(default["sections"]) == len({(c, i) for c, i, _, _ in sections})
    assert ("references" in default) == (len(sections) > len(API_SECTIONS))


@pytest.mark.parametrize("purpose", ["Edit", "review", "", None])
def test_edit_context_refuses_unknown_purpose(edit_context, purpose):
    compose, _ = edit_context
    assert compose(purpose=purpose) == {
        "error": f"unknown purpose {purpose!r}: use 'general' or 'edit'"}


# ---------- federation mechanics ----------

def test_fed_partial_status_when_slice_unreachable(island, tmp_path):
    refs = [mb.SliceRef(name="main", root=island),
            mb.SliceRef(name="ghost", root=tmp_path / "nope")]
    fed = mb.load_federation(refs)
    assert "ghost" in fed.unreachable
    out = mb.fed_list(fed)
    assert out["partial"] is True
    statuses = {s["slice"]: s["status"] for s in out["slice_status"]}
    assert statuses["ghost"] == "unreachable" and statuses["main"] == "ok"


def test_fed_get_missing_id_reports_partial(tmp_path):
    fed = mb.load_federation([mb.SliceRef(name="ghost", root=tmp_path / "nope")])
    out = mb.fed_get(fed, id="anything")
    assert "error" in out and out["partial"] is True


def test_fed_list_dedupes_and_sorts(island):
    out = mb.fed_list(_fed(island))
    ids = [e["id"] for e in out["results"]]
    assert len(ids) == len(set(ids))
    keys = [(e["kind"], e["subproject"], e["id"]) for e in out["results"]]
    assert keys == sorted(keys)


def test_duplicate_id_strict_raises(island):
    with pytest.raises(mb.DuplicateIdError):
        mb.load_corpus([("a", island), ("b", island)])


def test_duplicate_id_nonstrict_keeps_first(island):
    c = mb.load_corpus([("a", island), ("b", island)], strict_ids=False)
    assert "widget-rules" in c.by_id


def test_reload_picks_up_new_doc(tmp_path):
    reg = _build_island(tmp_path)
    fed = mb.load_federation(mb.parse_registry(reg))
    assert mb.fed_get(fed, id="late-doc").get("error")
    _write(tmp_path / "docs" / "specs", "late-doc", kind="spec", applies_to=[],
           tags=["late"], body="# Late\nadded after load\n")
    reloaded = fed.reload_if_stale()
    assert "main" in reloaded and "late-doc" in fed.slices["main"].by_id


# ---------- tool surface / wiring ----------

def test_all_eight_tools_registered():
    expected = {"docs.list", "docs.get", "docs.get_section", "docs.search_live",
                "docs.search_archive", "docs.resolve_path", "docs.resolve_term",
                "docs.compose_context"}
    assert {t.name for t in mb.TOOLS} == expected


def test_all_eight_tools_live_slice_and_federation():
    expected = {t.name for t in mb.TOOLS}
    assert len(expected) == 8
    assert set(mb.TOOL_DISPATCH) == expected
    assert set(mb.FED_DISPATCH) == expected


def test_build_server_smoke(island):
    assert mb.build_server(_corpus(island)) is not None
    assert mb.build_server(_fed(island), mb.FED_DISPATCH) is not None


def test_split_sections_and_token_estimate():
    secs = dict(mb._split_sections("# T\npre\n\n## Rule\nrule body\n\n## History\nhist\n"))
    assert "Rule" in secs and "rule body" in secs["Rule"]
    assert mb._estimate_tokens("abcd" * 10) == 10


def test_environment_path_to_document(commerce_path, commerce):
    import json
    import frontmatter
    from conftest import write_rule
    full = mb.fed_resolve_path(commerce, "checkout/api/refunds/src/retry.py")
    assert full == mb.fed_resolve_path(commerce, "src/retry.py", slice="refunds")
    assert full["lineage"] == ["@environment", "@island", "checkout", "api", "refunds"]
    assert [r["document_path"] for r in full["results"]] == [
        "checkout/api/refunds/docs/specs/retry-id.md",
        "checkout/api/refunds/docs/specs/refund-reason.md",
        "checkout/api/docs/specs/validate-request.md",
        "checkout/docs/specs/payment-attempt.md",
        "policies/docs/specs/order-id.md",
        str(commerce_path.parent.parent / "work/docs/specs/no-secrets.md")]
    for hit in full["results"]:
        doc = mb.fed_get(commerce, hit["id"], corpus=hit["corpus"])
        path = commerce_path.parent / hit["document_path"]
        assert doc["body"] == frontmatter.load(path).content
    section = mb.fed_get_section(commerce, "retry-id", "Contract", corpus="refunds")
    assert "refunds / retry-id" in section["body"]
    data = json.loads(commerce_path.read_text())
    data["environment_rules_root"] = "../personal"
    write_rule(commerce_path.parent.parent / "personal", "@environment", "personal-rule")
    commerce_path.write_text(json.dumps(data))
    personal = mb.load_federation(mb.parse_registry(commerce_path))
    assert mb.fed_resolve_path(personal, "catalog/file")["results"][0]["id"] == "order-id"
    assert mb.fed_resolve_path(personal, "catalog/file")["results"][-1]["id"] == "personal-rule"


def test_rules_follow_ancestry(commerce, commerce_path, tmp_path):
    from conftest import make_registry
    shared = {"no-secrets", "order-id"}
    checkout = shared | {"payment-attempt"}
    refunds = checkout | {"validate-request", "refund-reason"}
    for path, expected in [("checkout/api/refunds/src/retry.py", refunds | {"retry-id"}),
                           ("checkout/api/refunds/src/read.py", refunds),
                           ("checkout/web/src/retry.py", checkout),
                           ("catalog/src/retry.py", shared)]:
        answer = mb.fed_resolve_path(commerce, path)
        assert {hit["id"] for hit in answer["results"]} == expected
        context = mb.fed_compose_context(commerce, path=path, budget_tokens=1)
        assert {hit["id"] for hit in context["references"]} == expected
    reg = make_registry(tmp_path / "analytics", [("reports", ".", None)],
                        environment_rules_root="../work")
    fed = mb.load_federation(mb.parse_registry(reg))
    assert [h["id"] for h in mb.fed_resolve_path(fed, "src/retry.py")["results"]] == ["no-secrets"]
    assert mb.fed_resolve_path(commerce, "src/retry.py")["error"] == "slice_required"
    assert mb.fed_resolve_path(commerce, "../secret", slice="api")["error"]


def test_insert_intermediate_node(commerce_path):
    import json
    from conftest import write_rule
    base = commerce_path.parent
    data = json.loads(commerce_path.read_text())
    data["slices"][2]["parent"] = "extra"
    data["slices"].append(dict(name="extra", root="extra", parent="api"))
    (base / "extra/docs").mkdir(parents=True)
    commerce_path.write_text(json.dumps(data))
    fed = mb.load_federation(mb.parse_registry(commerce_path))
    def count(name):
        return len(mb.fed_resolve_path(fed, "src/retry.py", slice=name)["results"])
    assert count("refunds") == 6
    write_rule(base / "extra", "extra", "payment-attempt")
    fed.reload_if_stale()
    assert [count(n) for n in ("refunds", "api", "web", "catalog")] == [7, 4, 3, 2]
    assert mb.fed_get(fed, "payment-attempt")["error"] == "ambiguous_id"
    assert "extra /" in mb.fed_get(fed, "payment-attempt", corpus="extra")["body"]
    assert len(mb.fed_compose_context(fed, path="src/retry.py", slice="refunds")["sections"]) == 7


def test_deep_resolution(tmp_path):
    from conftest import write_rule
    refs = []
    for i in range(100):
        name = f"layer-{i}"
        write_rule(tmp_path / name, name, name)
        refs.append(mb.SliceRef(name, tmp_path / name, refs[-1].name if refs else None))
    fed = mb.load_federation(refs[::-1])
    hits = mb.fed_resolve_path(fed, "file", slice="layer-99")["results"]
    assert [hit["id"] for hit in hits] == [r.name for r in refs[::-1]]


def test_missing_parent_is_branch_local(commerce_path):
    (commerce_path.parent / "checkout/api").rename(commerce_path.parent / "offline")
    fed = mb.load_federation(mb.parse_registry(commerce_path))
    assert mb.fed_resolve_path(fed, "checkout/api/refunds/src/a")["partial"]
    assert not mb.fed_resolve_path(fed, "checkout/web/src/a")["partial"]


def test_strongest_glob_wins_in_both_orders(tmp_path):
    specs = tmp_path / "docs/specs"
    _write(specs, "other", kind="spec", applies_to=["src/*.py"], tags=["t"], body="other")
    for patterns in (["src/**", "src/main.py"], ["src/main.py", "src/**"]):
        _write(specs, "exact", kind="spec", applies_to=patterns, tags=["t"], body="exact")
        hits = mb.tool_resolve_path(_corpus(tmp_path), "src/main.py")
        assert [(h["id"], h["matched_glob"]) for h in hits] == [
            ("exact", "src/main.py"), ("other", "src/*.py")]


def test_exact_local_rule_keeps_ancestors(commerce):
    matches = mb.fed_resolve_path(commerce, "src/retry.py", slice="refunds")["results"]
    assert matches[0]["id"] == "retry-id"
    assert [m["depth"] for m in matches] == [4, 4, 3, 2, 1, 0]


@pytest.mark.parametrize("status", ["draft", "deprecated", "superseded"])
def test_only_active_governs(tmp_path, status):
    from conftest import write_rule
    path = write_rule(tmp_path, "main", "widget", status=status)
    fed = mb.load_federation([mb.SliceRef("main", tmp_path)])
    assert mb.fed_get(fed, "widget")["frontmatter"]["status"] == status
    assert mb.fed_resolve_path(fed, "src/x")["coverage"] == "uncovered"
    assert mb.fed_search_live(fed, "widget")["results"] == []
    assert mb.fed_compose_context(fed, question="widget", tags=["demo"])["candidates"] == []
    path.write_text(path.read_text().replace(status, "active"))
    fed.reload_if_stale()
    assert mb.fed_resolve_path(fed, "src/x")["coverage"] == "project"


def test_reload_with_old_index(tmp_path):
    import os
    from conftest import write_rule
    import doc_validator
    src = tmp_path / "src"
    src.mkdir()
    (src / "main.py").touch()
    doc = write_rule(tmp_path, "umbrella", "rule", "src/main.py")
    index = tmp_path / "docs/index.json"
    assert doc_validator.main([str(tmp_path), "--index", str(index)]) == 0
    original = index.read_bytes()
    fed = mb.load_federation([mb.SliceRef("main", tmp_path)])
    direct = _corpus(tmp_path)
    before = doc.stat().st_mtime_ns
    doc.write_text(doc.read_text().replace("main.py", "next.py"))
    os.utime(doc, ns=(before, before))
    assert fed.reload_if_stale() == ["main"]
    assert direct.reload_if_stale() == ["main"]
    for c in (direct, fed.slices["main"], _corpus(tmp_path)):
        assert not mb.tool_resolve_path(c, "src/main.py")
        assert mb.tool_resolve_path(c, "src/next.py")[0]["id"] == "rule"
        assert mb.tool_get(c, "rule")["frontmatter"]["applies_to"] == ["src/next.py"]
    doc = doc.rename(doc.with_name("new-name.md"))
    fed.reload_if_stale()
    assert mb.fed_get(fed, "rule")["path"].endswith("new-name.md")
    doc.unlink()
    fed.reload_if_stale()
    assert mb.fed_resolve_path(fed, "src/next.py")["results"] == []
    assert index.read_bytes() == original


def test_shared_reload(commerce, commerce_path, tmp_path):
    from conftest import make_registry, write_rule
    other = make_registry(tmp_path / "analytics", [("reports", ".", None)],
                          environment_rules_root="../work")
    personal = make_registry(tmp_path / "personal", [("notes", ".", None)])
    analytics = mb.load_federation(mb.parse_registry(other))
    isolated = mb.load_federation(mb.parse_registry(personal))
    write_rule(tmp_path / "work", "@environment", "extra")
    assert commerce.reload_if_stale() == analytics.reload_if_stale() == ["@environment"]
    assert isolated.reload_if_stale() == []
    write_rule(commerce_path.parent / "checkout", "checkout", "new-rule")
    commerce.reload_if_stale()
    for name in ("api", "refunds", "web", "catalog"):
        matches = mb.fed_resolve_path(commerce, "file", slice=name)["results"]
        assert ("new-rule" in {r["id"] for r in matches}) == (name != "catalog")
    assert analytics.reload_if_stale() == []


def test_reload_reports_failure_and_recovers(commerce, commerce_path):
    doc = commerce_path.parent / "checkout/docs/specs/payment-attempt.md"
    original = doc.read_text()
    doc.write_text("---\ninvalid: [\n---\n")
    commerce.reload_if_stale()
    assert mb.fed_resolve_path(commerce, "checkout/web/src/a")["partial"]
    assert not mb.fed_resolve_path(commerce, "catalog/src/a")["partial"]
    doc.write_text(original)
    commerce.reload_if_stale()
    assert not mb.fed_resolve_path(commerce, "checkout/web/src/a")["partial"]


def test_recursive_glob_never_outranks_exact_file(tmp_path):
    specs = tmp_path / "docs/specs"
    recursive = "src/**/*.py"
    _write(specs, "broad", kind="spec", applies_to=[recursive], tags=["t"], body="other")
    _write(specs, "exact", kind="spec", applies_to=[recursive, "src/main.py"], tags=["t"], body="exact")
    hits = mb.tool_resolve_path(_corpus(tmp_path), "src/main.py")
    assert [(h["id"], h["matched_glob"]) for h in hits] == [
        ("exact", "src/main.py"), ("broad", recursive)]
