"""Tests for the memo-bank docs validator (engine-generic: fixture-based).

Run from tools/docs-validator/ with: python3 -m pytest test_validator.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from doc_validator import (  # noqa: E402
    Registry,
    build_registry,
    parse_frontmatter_md,
    validate_doc,
)

FIXTURES = Path(__file__).parent / "fixtures"



# ---------------------------------------------------------------------------
# Fixture-level tests (synthetic edge cases under fixtures/)
# ---------------------------------------------------------------------------

def _validate_fixture(name: str, extra_registry: Registry | None = None) -> list:
    """Parse one fixture file and validate it against a minimal registry."""
    doc = parse_frontmatter_md(FIXTURES / name)
    assert doc is not None
    reg = extra_registry or Registry()
    return validate_doc(doc, reg)


def test_valid_spec_passes():
    issues = _validate_fixture("valid-spec.md")
    errors = [i for i in issues if i.level == "error"]
    assert errors == [], errors


def test_valid_archive_passes_latent_admissibility():
    """Archive with produced: null and applies_to matching zero files is admissible."""
    issues = _validate_fixture("valid-archive.md")
    errors = [i for i in issues if i.level == "error"]
    assert errors == [], errors


def test_missing_required_fields_fails():
    issues = _validate_fixture("invalid-missing-required.md")
    errors = [i for i in issues if i.level == "error"]
    msgs = " ".join(i.msg for i in errors)
    # The fixture is missing these specific required fields; assert each is flagged.
    # (The fixture HAS id, kind, title, indexed — so those won't appear in errors.)
    for required in ["subproject", "status", "owner",
                     "last_reviewed", "applies_to", "tags", "related"]:
        assert required in msgs, f"expected error mentioning '{required}': {msgs}"


def test_archive_indexed_true_fails():
    issues = _validate_fixture("invalid-archive-indexed.md")
    errors = [i for i in issues if i.level == "error"]
    msgs = " ".join(i.msg for i in errors)
    assert "indexed: false" in msgs or "must have indexed: false" in msgs, msgs


def test_dangling_ref_fails():
    issues = _validate_fixture("invalid-dangling-ref.md")
    errors = [i for i in issues if i.level == "error"]
    msgs = " ".join(i.msg for i in errors)
    assert "this-spec-does-not-exist-anywhere" in msgs, msgs
    assert "also-not-real" in msgs, msgs


# Live-corpus tests (golden archive fixture, whole-corpus registry build, schema
# self-validation) are INSTANCE concerns — they assert a particular project's
# corpus, so they live with that project, not in the engine.





# ---------------------------------------------------------------------------
# Index generation — generic: built over a tmp corpus, not any live project
# ---------------------------------------------------------------------------

def _tmp_corpus(tmp_path):
    """A minimal one-doc corpus, built from the valid-spec fixture."""
    specs = tmp_path / "docs" / "specs"
    specs.mkdir(parents=True)
    (specs / "valid-spec.md").write_text((FIXTURES / "valid-spec.md").read_text())
    return tmp_path


def test_build_index_shape(tmp_path):
    """The generated index has the expected top-level shape and doc entries."""
    from doc_validator import build_index, build_registry

    root = _tmp_corpus(tmp_path)
    reg, _ = build_registry(root)
    index = build_index(root, reg)

    for key in ("version", "schema", "generated_at", "stats", "docs", "haft_carriers"):
        assert key in index, f"missing top-level key: {key}"
    assert index["version"] == 1
    assert index["schema"] == "schema-frontmatter-v1"
    assert index["stats"]["docs_count"] == len(index["docs"])
    assert index["stats"]["haft_count"] == len(index["haft_carriers"])
    for entry in index["docs"]:
        for field_name in ("id", "kind", "subproject", "title", "path",
                           "applies_to", "tags", "related", "indexed"):
            assert field_name in entry, f"index entry missing {field_name}: {entry}"


def test_index_is_json_serializable(tmp_path):
    """The index must round-trip through JSON (dates coerced to strings)."""
    import json

    from doc_validator import build_index, build_registry

    root = _tmp_corpus(tmp_path)
    reg, _ = build_registry(root)
    assert json.loads(json.dumps(build_index(root, reg)))["version"] == 1


def _spec(root: Path, doc_id: str, tags: list[str], body: str = "",
          status: str = "active", subproject: str = "umbrella") -> Path:
    specs = root / "docs" / "specs"
    specs.mkdir(parents=True, exist_ok=True)
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "x.py").touch()
    tag_lines = "\n".join(f"  - {t}" for t in tags)
    path = specs / f"{doc_id}.md"
    path.write_text(f"""---
id: {doc_id}
kind: spec
subproject: {subproject}
title: {doc_id}
owner: test
status: {status}
last_reviewed: 2026-09-28
applies_to:
  - src/**
tags:
{tag_lines}
related: []
indexed: true
---

# {doc_id}

{body}
""")
    return path


# Subproject enum — one value per slice in the island's .island-slices.json,
# found from the corpus root upward. No registry -> the legacy default set.
# ---------------------------------------------------------------------------

def _registry(island: Path, *names: str) -> None:
    import json
    slices = [{"name": n, "root": "." if n == "umbrella" else f"services/{n}"}
              for n in names]
    (island / ".island-slices.json").write_text(
        json.dumps({"island": "shop", "version": 1, "slices": slices}))


def test_a_subproject_the_registry_declares_passes(tmp_path, capsys):
    from doc_validator import main
    _registry(tmp_path, "umbrella", "api")
    _spec(tmp_path, "orders", [], subproject="api")
    assert main([str(tmp_path)]) == 0, capsys.readouterr().err


def test_a_subproject_the_registry_does_not_declare_fails(tmp_path, capsys):
    from doc_validator import main
    _registry(tmp_path, "umbrella", "api")
    _spec(tmp_path, "orders", [], subproject="game-app")
    assert main([str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "subproject 'game-app' not in ['api', 'umbrella']" in err, err


def test_a_slice_root_uses_the_registry_of_its_enclosing_island(tmp_path, capsys):
    """Validating a slice root (here a nested sub-repo) walks up to the island."""
    from doc_validator import main
    _registry(tmp_path, "umbrella", "api")
    slice_root = tmp_path / "services" / "api"
    (slice_root / ".git").mkdir(parents=True)
    _spec(slice_root, "orders", [], subproject="api")
    assert main([str(slice_root)]) == 0, capsys.readouterr().err


def test_no_registry_falls_back_to_the_default_subprojects(tmp_path, capsys):
    from doc_validator import SUBPROJECTS, main
    assert SUBPROJECTS == {"umbrella", "server", "frontend", "game-app"}
    _spec(tmp_path, "arena", [], subproject="game-app")
    assert main([str(tmp_path)]) == 0, capsys.readouterr().err
    _spec(tmp_path, "orders", [], subproject="api")
    assert main([str(tmp_path)]) == 1
    assert "subproject 'api' not in" in capsys.readouterr().err


def test_inherited_pattern_only_matches_descendant(tmp_path):
    import json
    from doc_validator import main
    (tmp_path / ".island-slices.json").write_text(json.dumps({
        "slices": [{"name": "client", "root": "client"},
                   {"name": "app", "root": "app", "parent": "client"}],
        "rules_root": "rules"}))
    for owner in ("client", "app"):
        doc = _spec(tmp_path / owner, "widget", [], subproject=owner)
        doc.write_text(doc.read_text().replace("src/**", "src/child.py"))
    (tmp_path / "app/src/child.py").touch()
    assert main([str(tmp_path / "client")]) == 0
    (tmp_path / "app/src/child.py").unlink()
    assert main([str(tmp_path / "app")]) == 1
    shared = _spec(tmp_path / "rules", "common", [], subproject="'@island'")
    shared.write_text(shared.read_text().replace("src/**", "lib/**"))
    assert main([str(tmp_path / "rules")]) == 0
    shared.write_text(shared.read_text().replace("lib/**", "../outside"))
    assert main([str(tmp_path / "rules")]) == 1


def test_invalid_staged_valid_local(tmp_path):
    import subprocess
    from conftest import make_registry, write_rule
    from doc_validator import main
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args])
    git("init", "-q")
    reg = make_registry(tmp_path, [("a", "a", None), ("b", "b", None)])
    write_rule(tmp_path / "a", "a", "valid")
    doc = write_rule(tmp_path / "b", "b", "invalid", status="invalid-value")
    git("add", ".")
    before = git("ls-files", "-s")
    doc.write_text(doc.read_text().replace("invalid-value", "active"))
    assert main([str(tmp_path), "--staged", "--registry", str(reg)]) == 1
    assert git("ls-files", "-s") == before
    assert not (tmp_path / "a/docs/index.json").exists()


def test_nested_child_uses_consumer_relative_pattern(tmp_path):
    from conftest import make_registry, write_rule
    from doc_validator import main
    make_registry(tmp_path, [("parent", ".", None), ("child", "child", "parent")])
    src = tmp_path / "child/src"
    src.mkdir()
    (src / "a.py").touch()
    doc = write_rule(tmp_path, "parent", "local", "child/src/a.py")
    assert main([str(tmp_path)]) == 1
    doc.write_text(doc.read_text().replace("child/src/a.py", "src/a.py"))
    assert main([str(tmp_path)]) == 0
