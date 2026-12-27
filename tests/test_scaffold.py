"""`memobank init` scaffolds a PROJECT, never an engine copy.

The defining property after the engine/instance split: a prepared project holds
only its own config, corpus and templates — nothing engine-shaped — so it cannot
carry a forked engine that ages independently.
"""
import json
import os
import re
import subprocess
from pathlib import Path

import scaffold as sc

ENGINE = Path(__file__).resolve().parents[1]   # repo root


def test_plan_writes_is_config_and_docs_only():
    rels = sc.plan_writes([("umbrella", "."), ("api", "services/api")])
    assert ".island-slices.json" in rels and "AGENTS.md" in rels and "Makefile" in rels
    assert "docs/_templates/spec-template.md" in rels
    assert "docs/specs/schema-frontmatter-v1.md" in rels
    assert "services/api/docs/specs/" in rels
    # nothing engine-shaped is ever written into a project
    assert not any(r.endswith(".py") for r in rels), rels


def test_render_registry_defaults():
    reg = json.loads(sc.render_registry("myproj", [("umbrella", ".")]))
    assert reg["island"] == "myproj"
    assert reg["slices"] == [{"name": "umbrella", "root": "."}]
    assert reg["source_globs"] == ["src/**"]
    assert reg["schema"] == "docs/specs/schema-frontmatter-v1.md"


def test_render_agents_fills_placeholders_and_keeps_both_loops():
    tmpl = (ENGINE / "templates" / "AGENTS.template.md").read_text()
    out = sc.render_agents(tmpl, "MyProj", [("umbrella", "."), ("api", "services/api")])
    assert "REPLACE" not in out
    assert "MyProj" in out and "services/api" in out
    assert "## START HERE — load context before you edit" in out
    assert "Keep docs in sync — drift check" in out


def test_render_mcp_merges_and_uses_the_installed_console_script():
    existing = json.dumps({"mcpServers": {"other": {"command": "x"}}})
    out = json.loads(sc.render_mcp(existing, Path("/t")))
    assert "other" in out["mcpServers"]                       # never clobbered
    assert out["mcpServers"]["memo-bank"]["command"] == "memobank"   # no engine path


def test_makefile_targets_call_the_installed_engine():
    mk = sc.render_makefile()
    for target in ("validate:", "coverage-loop:", "drift-check:", "serve:"):
        assert target in mk
    assert "memobank " in mk
    assert "tools/memo-bank" not in mk                        # no vendored engine path


def test_makefile_falls_back_to_the_project_venv():
    mk = sc.render_makefile()
    assert re.search(r"^MEMOBANK \?= .*\.venv/bin/memobank", mk, re.M), mk
    # every recipe goes through $(MEMOBANK); a bare `memobank` fails venv-only installs
    assert not re.search(r"^\tmemobank\b", mk, re.M), mk
    assert "$(MEMOBANK) validate" in mk


def test_makefile_can_install_the_hook():
    mk = sc.render_makefile()
    assert re.search(r"^install-hooks:", mk, re.M)
    assert "hooks/pre-commit" in mk


def test_agents_md_only_names_make_targets_the_makefile_defines():
    tmpl = (ENGINE / "templates" / "AGENTS.template.md").read_text()
    out = sc.render_agents(tmpl, "p", [("umbrella", ".")])
    referenced = set(re.findall(r"\bmake ([a-z][a-z-]*)", out))
    defined = set(re.findall(r"^([a-z][a-z-]*):", sc.render_makefile(), re.M))
    assert referenced, "AGENTS.md should point at the make targets"
    assert referenced <= defined, f"AGENTS.md names missing targets: {referenced - defined}"


def test_spec_template_lists_this_projects_slices_as_the_subproject_enum():
    tmpl = (ENGINE / "templates" / "spec-template.md").read_text()
    out = sc.render_spec_template(tmpl, [("umbrella", "."), ("api", "services/api")])
    enum_line = next(ln for ln in out.splitlines() if ln.strip().startswith("subproject "))
    assert enum_line.split(None, 1)[1] == "umbrella | api"
    assert "game-app" not in out


def test_dry_run_writes_nothing(tmp_path):
    assert sc.run(tmp_path, "p", [("umbrella", ".")], dry_run=True) == 0
    assert list(tmp_path.iterdir()) == []


def test_run_prepares_a_project_without_any_engine_code(tmp_path):
    assert sc.run(tmp_path, "p", [("umbrella", ".")]) == 0
    assert json.loads((tmp_path / ".island-slices.json").read_text())["island"] == "p"
    assert "REPLACE" not in (tmp_path / "AGENTS.md").read_text()
    assert (tmp_path / "docs/specs").is_dir()
    assert (tmp_path / "docs/_templates/spec-template.md").exists()
    assert (tmp_path / "docs/specs/schema-frontmatter-v1.md").exists()
    # the whole point: no engine module lands in the project
    assert not (tmp_path / "memo_bank.py").exists()
    assert not (tmp_path / "tools").exists()
    assert list(tmp_path.rglob("*.py")) == []


def test_run_renders_the_spec_template_with_the_slice_names(tmp_path):
    sc.run(tmp_path, "p", [("umbrella", "."), ("api", "services/api")])
    tmpl = (tmp_path / "docs/_templates/spec-template.md").read_text()
    assert "umbrella | api" in tmpl and "game-app" not in tmpl


def _git_init(path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(path)], check=True)


def test_run_writes_the_hook_and_installs_it_into_git(tmp_path):
    _git_init(tmp_path)
    sc.run(tmp_path, "p", [("umbrella", ".")])
    engine_hook = (ENGINE / "hooks" / "pre-commit").read_text()
    project_hook = tmp_path / "hooks" / "pre-commit"
    installed = tmp_path / ".git" / "hooks" / "pre-commit"
    assert project_hook.read_text() == engine_hook
    assert installed.read_text() == engine_hook
    assert os.access(installed, os.X_OK) and os.access(project_hook, os.X_OK)


def test_run_without_git_still_writes_the_project_hook(tmp_path):
    sc.run(tmp_path, "p", [("umbrella", ".")])
    assert (tmp_path / "hooks" / "pre-commit").exists()
    assert not (tmp_path / ".git").exists()


def test_run_never_clobbers_a_foreign_git_hook(tmp_path):
    _git_init(tmp_path)
    mine = tmp_path / ".git" / "hooks" / "pre-commit"
    mine.write_text("#!/bin/sh\necho my own hook\n")
    sc.run(tmp_path, "p", [("umbrella", ".")], force=True)
    assert mine.read_text() == "#!/bin/sh\necho my own hook\n"


def test_run_force_replaces_a_stale_memobank_hook(tmp_path):
    _git_init(tmp_path)
    stale = tmp_path / ".git" / "hooks" / "pre-commit"
    stale.write_text("#!/bin/sh\n# memo-bank demand-driven coverage loop\n"
                     'py="$island/tools/memo-bank/.venv/bin/python"\n')
    sc.run(tmp_path, "p", [("umbrella", ".")])
    assert "tools/memo-bank" in stale.read_text()             # no --force: left alone
    sc.run(tmp_path, "p", [("umbrella", ".")], force=True)
    assert stale.read_text() == (ENGINE / "hooks" / "pre-commit").read_text()
