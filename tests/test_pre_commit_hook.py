"""hooks/pre-commit runs the INSTALLED engine, and only nudges — except the validator.

The hook used to call a vendored `tools/memo-bank/.venv/bin/python` and exit 0
when that path was missing, so a project scaffolded the documented way installed
a hook that silently did nothing. These tests run the real hook against a fake
`memobank` that logs its argv, in a throwaway git repo with a controlled PATH.
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ENGINE = Path(__file__).resolve().parents[1]
HOOK = ENGINE / "hooks" / "pre-commit"

FAKE_MEMOBANK = """#!/bin/sh
echo "$0 $*" >> "$MB_LOG"
if [ "$1" = validate ]; then
  prev=""
  for a in "$@"; do
    [ "$prev" = "--index" ] && echo '{}' > "$a"
    prev="$a"
  done
  exit "${FAKE_VALIDATE_RC:-0}"
fi
exit 0
"""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout


def _fake_memobank(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FAKE_MEMOBANK)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


@pytest.fixture
def island(tmp_path: Path) -> Path:
    repo = (tmp_path / "proj").resolve()
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / ".island-slices.json").write_text('{"island": "p", "slices": []}\n')
    return repo


def _run_hook(cwd: Path, *, path_dirs: tuple[Path, ...] = (), env: dict | None = None):
    """Run the hook with a PATH holding only git + the given dirs (never a real memobank)."""
    sysbin = cwd.parent / "sysbin"
    if not sysbin.exists():
        sysbin.mkdir()
        (sysbin / "git").symlink_to(shutil.which("git"))
    log = cwd.parent / "memobank.log"
    full_env = {
        "PATH": os.pathsep.join([*map(str, path_dirs), str(sysbin), "/usr/bin", "/bin"]),
        "HOME": str(cwd.parent),
        "MB_LOG": str(log),
        **(env or {}),
    }
    proc = subprocess.run(["sh", str(HOOK)], cwd=cwd, env=full_env,
                          capture_output=True, text=True)
    calls = log.read_text().splitlines() if log.exists() else []
    return proc, calls


def test_hook_does_not_reference_the_vendored_engine_layout():
    text = HOOK.read_text()
    assert "tools/memo-bank" not in text
    assert "coverage_loop.py" not in text


def test_hook_is_silent_when_no_engine_is_installed(island):
    proc, calls = _run_hook(island)
    assert proc.returncode == 0
    assert calls == []


def test_hook_runs_both_loops_via_the_project_venv(island):
    mb = _fake_memobank(island / ".venv" / "bin" / "memobank")
    proc, calls = _run_hook(island)
    reg = island / ".island-slices.json"
    assert proc.returncode == 0, proc.stderr
    assert f"{mb} coverage --mode staged --registry {reg}" in calls
    assert f"{mb} drift --registry {reg}" in calls


def test_hook_prefers_memobank_on_path_over_the_venv(island):
    _fake_memobank(island / ".venv" / "bin" / "memobank")
    on_path = _fake_memobank(island.parent / "pathbin" / "memobank")
    proc, calls = _run_hook(island, path_dirs=(on_path.parent,))
    assert proc.returncode == 0, proc.stderr
    assert calls and all(c.startswith(f"{on_path} ") for c in calls), calls


def test_hook_falls_back_to_the_MEMOBANK_env_var(island):
    mb = _fake_memobank(island.parent / "elsewhere" / "memobank")
    proc, calls = _run_hook(island, env={"MEMOBANK": str(mb)})
    assert proc.returncode == 0, proc.stderr
    assert calls and all(c.startswith(f"{mb} ") for c in calls), calls


def test_hook_does_nothing_outside_an_island(island):
    (island / ".island-slices.json").unlink()
    on_path = _fake_memobank(island.parent / "pathbin" / "memobank")
    proc, calls = _run_hook(island, path_dirs=(on_path.parent,))
    assert proc.returncode == 0
    assert calls == []


def test_hook_finds_the_island_from_a_nested_sub_repo(island):
    mb = _fake_memobank(island / ".venv" / "bin" / "memobank")
    sub = island / "server"
    sub.mkdir()
    _git(sub, "init", "-q")
    proc, calls = _run_hook(sub)
    assert proc.returncode == 0, proc.stderr
    assert f"{mb} drift --registry {island / '.island-slices.json'}" in calls


def test_staged_doc_dispatches_snapshot_validation(island):
    mb = _fake_memobank(island / ".venv" / "bin" / "memobank")
    (island / "docs" / "specs").mkdir(parents=True)
    (island / "docs" / "specs" / "a.md").write_text("---\nid: a\n---\n")
    _git(island, "add", "docs/specs/a.md")

    proc, calls = _run_hook(island)

    assert proc.returncode == 0, proc.stderr
    assert f"{mb} validate {island} --staged --registry {island / '.island-slices.json'}" in calls


def test_validator_failure_blocks_the_commit(island):
    _fake_memobank(island / ".venv" / "bin" / "memobank")
    (island / "docs").mkdir()
    (island / "docs" / "a.md").write_text("broken\n")
    _git(island, "add", "docs/a.md")

    proc, _ = _run_hook(island, env={"FAKE_VALIDATE_RC": "1"})

    assert proc.returncode == 1
    assert "validator failed" in proc.stderr


def test_commit_without_staged_docs_skips_the_validator(island):
    _fake_memobank(island / ".venv" / "bin" / "memobank")
    (island / "src").mkdir()
    (island / "src" / "x.py").write_text("x = 1\n")
    _git(island, "add", "src/x.py")

    proc, calls = _run_hook(island)

    assert proc.returncode == 0, proc.stderr
    assert not any(" validate " in c for c in calls), calls
    assert any(" coverage " in c for c in calls), calls


def test_partially_staged_nested_spec(island):
    import json
    import sys
    from conftest import make_registry, write_rule
    make_registry(island, [("web", "services/web", None), ("api", "api", None)])
    web = island / "services/web"
    spec = write_rule(web, "web", "local", "src/a.py")
    write_rule(island / "api", "api", "other")
    (web / "src").mkdir()
    (web / "src/a.py").touch()
    _git(island, "add", ".")
    spec.write_text(spec.read_text().replace("a.py", "b.py"))
    (web / "src/a.py").unlink()
    proc, _ = _run_hook(island, path_dirs=(Path(sys.executable).parent,))
    assert proc.returncode == 0, proc.stderr
    staged = json.loads(_git(island, "show", ":services/web/docs/index.json"))
    assert staged["docs"][0]["applies_to"] == ["src/a.py"]
    assert "src/a.py" in _git(island, "show", ":services/web/docs/specs/local.md")
    assert "src/b.py" in spec.read_text()
    assert json.loads(_git(island, "show", ":api/docs/index.json"))["stats"]["docs_count"] == 1
    assert not (web / "src/a.py").exists()


def test_staged_rename_and_deletion(island):
    import json
    from conftest import make_registry, write_rule
    import doc_validator
    reg = make_registry(island, [("root", ".", None)])
    doc = write_rule(island, "root", "local")
    _git(island, "add", ".")
    assert doc_validator.validate_staged(island, reg) == 0
    for cmd in [("mv", "docs/specs/local.md", "docs/specs/new.md"),
                ("rm", "docs/specs/new.md")]:
        _git(island, "-c", "user.email=t@t", "-c", "user.name=test", "-c",
             "commit.gpgsign=false", "commit", "-qm", "snapshot")
        _git(island, *cmd)
        assert doc_validator.validate_staged(island, reg) == 0
        docs = json.loads(_git(island, "show", ":docs/index.json"))["docs"]
        assert [d["path"] for d in docs] == (["docs/specs/new.md"] if cmd[0] == "mv" else [])


def test_staged_index_preserves_untracked_file(island):
    import json
    from conftest import make_registry, write_rule
    from doc_validator import validate_staged
    reg = make_registry(island, [("web", "web", None)])
    write_rule(island / "web", "web", "local")
    _git(island, "add", ".")
    index = island / "web/docs/index.json"
    index.write_text("mine")
    assert validate_staged(island, reg) == 0
    assert index.read_text() == "mine"
    assert json.loads(_git(island, "show", ":web/docs/index.json"))["docs"][0]["id"] == "local"


def test_staged_registry_precedes_local_edits(island):
    from conftest import make_registry, write_rule
    from doc_validator import validate_staged
    reg = make_registry(island, [("web", "web", None)])
    write_rule(island / "web", "web", "local")
    _git(island, "add", ".")
    reg.write_text("{")
    assert validate_staged(island, reg) == 0
    assert reg.read_text() == "{"
    assert "local" in _git(island, "show", ":web/docs/index.json")


@pytest.mark.parametrize("filename,remove_registry", [('a"b.md', False), ("a.md", True)])
def test_hook_blocks_unusual_staged_docs(island, filename, remove_registry):
    _fake_memobank(island / ".venv/bin/memobank")
    docs = island / "web/docs/specs"
    docs.mkdir(parents=True)
    (docs / filename).write_text("broken")
    _git(island, "add", "web", ".island-slices.json")
    if remove_registry:
        (island / ".island-slices.json").unlink()
    proc, calls = _run_hook(island, env={"FAKE_VALIDATE_RC": "1"})
    assert proc.returncode == 1, calls


def _commit_all(repo: Path, message: str) -> None:
    _git(repo, "add", ".")
    _git(repo, "-c", "user.email=t@example.invalid", "-c", "user.name=Test",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null",
         "commit", "-qm", message)


def _memory_registry(repo: Path, **options) -> Path:
    from conftest import make_registry
    return make_registry(repo, [], island="memory", version=1,
                         rules_root="server", **options)


def test_trunk_skips_index_but_validates_staged_docs(island, capsys):
    from conftest import write_rule
    import doc_validator
    reg = _memory_registry(island, stage_index=False)
    server = island / "server"
    rule = write_rule(server, "@island", "server-rules")
    old_index = server / "docs/index.json"
    old_index.write_text("old\n")
    (island / "notes.txt").write_text("one\n")
    _commit_all(island, "M1")

    added = write_rule(server, "@island", "new-rule")
    (island / "notes.txt").write_text("two\n")
    _git(island, "add", "server/docs/specs/new-rule.md", "notes.txt")
    before = _git(island, "ls-files", "--stage")

    assert doc_validator.validate_staged(island, reg) == 0
    assert _git(island, "ls-files", "--stage") == before
    assert old_index.read_text() == "old\n"
    assert [p for p in island.rglob("index.json")] == [old_index]

    valid = added.read_text()
    added.write_text(valid.replace("status: active", "status: nonsense"))
    _git(island, "add", "server/docs/specs/new-rule.md")
    added.write_text(valid)
    before = _git(island, "ls-files", "--stage")
    capsys.readouterr()

    assert doc_validator.validate_staged(island, reg) == 1
    assert "status 'nonsense' not allowed" in capsys.readouterr().err
    assert _git(island, "ls-files", "--stage") == before
    assert added.read_text() == valid
    assert rule.exists()

    explicit = island.parent / "explicit.json"
    assert doc_validator.main([str(server), "--index", str(explicit)]) == 0
    assert explicit.exists()


@pytest.mark.parametrize("staged,working", [(False, True), (True, False), (False, "no")])
def test_staged_index_policy_wins(island, staged, working):
    from conftest import write_rule
    from doc_validator import validate_staged
    reg = _memory_registry(island, stage_index=staged)
    write_rule(island / "server", "@island", "server-rules")
    _git(island, "add", ".")
    _memory_registry(island, stage_index=working)

    assert validate_staged(island, reg) == 0
    tracked = _git(island, "ls-files").splitlines()
    assert ("server/docs/index.json" in tracked) is staged
    assert (island / "server/docs/index.json").exists() is staged


@pytest.mark.parametrize("options", [{}, {"stage_index": True}])
def test_default_still_stages_index(island, options):
    import json
    from conftest import write_rule
    from doc_validator import validate_staged
    reg = _memory_registry(island, **options)
    write_rule(island / "server", "@island", "server-rules")
    _git(island, "add", ".")

    assert validate_staged(island, reg) == 0
    staged = json.loads(_git(island, "show", ":server/docs/index.json"))
    assert [d["id"] for d in staged["docs"]] == ["server-rules"]
    assert (island / "server/docs/index.json").exists()


def test_two_writers_share_a_memory_repository(tmp_path, monkeypatch):
    """Real commits through the real hook, running this checkout's engine."""
    import sys
    from conftest import write_rule
    import doc_validator

    shim = tmp_path / "bin/memobank"
    shim.parent.mkdir()
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{ENGINE / "cli.py"}" "$@"\n')
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim.parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)

    def git(repo, *args, check=True):
        return subprocess.run(["git", "-C", str(repo), *args], check=check,
                              capture_output=True, text=True)

    main = tmp_path / "memory"
    main.mkdir()
    git(main, "init", "-q", "-b", "trunk")
    for key, value in [("user.name", "Test"), ("user.email", "t@example.invalid"),
                       ("commit.gpgsign", "false"), ("core.hooksPath", str(HOOK.parent))]:
        git(main, "config", key, value)

    def writer(name):
        path = tmp_path / name
        git(main, "worktree", "add", "-q", "-b", name, str(path), "trunk")
        return path

    def commit(repo, message, check=True):
        git(repo, "add", "server")
        return git(repo, "commit", "-qm", message, check=check)

    def head(repo):
        return git(repo, "rev-parse", "HEAD").stdout.strip()

    _memory_registry(main, stage_index=False)
    write_rule(main / "server", "@island", "base-rule")
    git(main, "add", ".")
    git(main, "commit", "-qm", "M1")
    m1 = head(main)

    first, second = writer("first"), writer("second")
    write_rule(first / "server", "@island", "first-rule")
    commit(first, "first")
    write_rule(second / "server", "@island", "second-rule")
    commit(second, "second")

    git(main, "merge", "-q", "--ff-only", "first")
    git(second, "rebase", "-q", "trunk")
    subprocess.run(["memobank", "validate", str(second / "server")], check=True,
                   capture_output=True, text=True)
    registry, issues = doc_validator.build_registry(second / "server")
    assert issues == []
    ids = [d["id"] for d in doc_validator.build_index(second / "server", registry)["docs"]]
    assert ids == ["base-rule", "first-rule", "second-rule"]
    git(main, "merge", "-q", "--ff-only", "second")
    assert git(main, "diff", "--name-only", m1, "HEAD").stdout.splitlines() == [
        "server/docs/specs/first-rule.md", "server/docs/specs/second-rule.md"]
    assert not list(tmp_path.rglob("index.json"))

    third, fourth = writer("third"), writer("fourth")
    for repo in (third, fourth):
        rule = repo / "server/docs/specs/base-rule.md"
        rule.write_text(rule.read_text().replace("Contract for", f"The {repo.name} contract for"))
        commit(repo, repo.name)
    git(main, "merge", "-q", "--ff-only", "third")
    rebase = git(fourth, "rebase", "trunk", check=False)
    assert rebase.returncode != 0
    assert git(fourth, "diff", "--name-only", "--diff-filter=U").stdout.splitlines() == [
        "server/docs/specs/base-rule.md"]
    conflicted = (fourth / "server/docs/specs/base-rule.md").read_text()
    assert "<<<<<<<" in conflicted
    assert "The third contract" in conflicted and "The fourth contract" in conflicted
    git(fourth, "rebase", "--abort")

    broken = writer("broken")
    rule = broken / "server/docs/specs/base-rule.md"
    valid = rule.read_text()
    rule.write_text(valid.replace("status: active", "status: nonsense"))
    git(broken, "add", "server")
    rule.write_text(valid)
    before = head(broken)
    refused = git(broken, "commit", "-qm", "broken", check=False)
    assert refused.returncode != 0
    assert "status 'nonsense' not allowed" in refused.stderr
    assert head(broken) == before
