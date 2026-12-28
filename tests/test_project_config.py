import json
from pathlib import Path

import pytest

import project_config as pc


def _write(tmp_path, obj):
    p = tmp_path / ".island-slices.json"
    p.write_text(json.dumps(obj))
    return p


def test_defaults_for_bare_registry(tmp_path):
    (tmp_path / "frontend").mkdir()
    reg = _write(tmp_path, {"island": "x", "version": 1,
                            "slices": [{"name": "frontend", "root": "frontend"}]})
    cfg = pc.load(reg)
    assert cfg.island == "x"
    assert [s.name for s in cfg.slices] == ["frontend"]
    assert cfg.source_globs == ["src/**"]          # default
    assert cfg.benchmark_tasks_path is None
    assert cfg.gold_queries_path is None
    assert cfg.schema_path is None


def test_reads_extended_fields(tmp_path):
    (tmp_path / "frontend").mkdir()
    reg = _write(tmp_path, {
        "island": "x", "version": 1,
        "slices": [{"name": "frontend", "root": "frontend"}],
        "source_globs": ["app/**", "lib/**"],
        "eval": {"benchmark_tasks": "data/tasks.yaml", "gold_queries": "data/gold.yaml"},
        "schema": "docs/specs/schema.md",
    })
    cfg = pc.load(reg)
    assert cfg.source_globs == ["app/**", "lib/**"]
    assert cfg.benchmark_tasks_path == (tmp_path / "data/tasks.yaml").resolve()
    assert cfg.gold_queries_path == (tmp_path / "data/gold.yaml").resolve()
    assert cfg.schema_path == (tmp_path / "docs/specs/schema.md").resolve()


def test_flat_registry_compatibility(tmp_path):
    cfg = pc.load(_write(tmp_path, {"slices": [{"name": "one", "root": "."}]}))
    assert pc.lineage(cfg.slices, "one") == ["one"]


def test_deep_lineage(tmp_path):
    names = [f"level-{n}" for n in range(100)]
    entries = [{"name": name, "root": name, "parent": names[i-1] if i else None}
               for i, name in enumerate(names)]
    cfg = pc.load(_write(tmp_path, {"slices": entries[::-1], "rules_root": "policies",
                                    "environment_rules_root": str(tmp_path.parent)}))
    assert pc.lineage(cfg.slices, names[-1]) == names
    assert {r.name: r.root for r in cfg.slices if r.shared} == {
        "@environment": tmp_path.parent, "@island": tmp_path / "policies"}


def test_invalid_parent_chains(tmp_path):
    import pytest
    for pairs in [[("api", "missing")], [("api", "api")], [("api", None), ("api", None)],
                  [("api", "web"), ("web", "api")], [("@island", None)]]:
        with pytest.raises(ValueError, match=pairs[0][0]):
            pc.load(_write(tmp_path, {"slices": [
                {"name": name, "root": name, "parent": parent} for name, parent in pairs]}))


def test_stage_index_defaults_to_true_and_can_be_turned_off(tmp_path):
    assert pc.load(_write(tmp_path, {"slices": []})).stage_index is True
    assert pc.load(_write(tmp_path, {"slices": [], "stage_index": True})).stage_index is True
    assert pc.load(_write(tmp_path, {"slices": [], "stage_index": False})).stage_index is False


@pytest.mark.parametrize("value", ["false", 0, 1, None, []])
def test_stage_index_rejects_non_booleans(tmp_path, value):
    with pytest.raises(ValueError, match="stage_index must be true or false"):
        pc.load(_write(tmp_path, {"slices": [], "stage_index": value}))
