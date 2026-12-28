"""A shared memory checkout is read only when it is exactly an approved commit."""
import asyncio
import importlib.util
import json
import re
import subprocess
import sys

import pytest

from conftest import write_rule
from test_shared_trunk import (ROOT, _consumer, _contract, _git, _keys, _resolve,
                               _session, _shared_memory)

SCRIPT = ROOT / "scripts/check_memory_snapshot.py"
_spec = importlib.util.spec_from_file_location("check_memory_snapshot", SCRIPT)
checker = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(checker)

RULE = "server/docs/specs/server-rules.md"
SHARED_TEXT = "Rotate the release token after every deploy."


@pytest.fixture
def memory(tmp_path):
    root = tmp_path / "memory"
    _shared_memory(root)
    return root


def _head(repo):
    return _git(repo, "rev-parse", "HEAD").strip()


def _commit(repo):
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")
    return _head(repo)


def _edit(repo, old, new, path=RULE):
    doc = repo / path
    text = doc.read_text()
    assert old in text
    doc.write_text(text.replace(old, new))


def _clone(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    _git(source.parent, "clone", "-q", str(source), str(target))
    return target


def _cli(root, commit):
    return subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), "--commit", commit],
                          capture_output=True, text=True)


def test_verified_snapshot(memory, tmp_path, monkeypatch):
    commit = _head(memory)
    result = checker.check_snapshot(memory, commit)
    assert set(result) == {"memory_commit", "content_digest"}
    assert result["memory_commit"] == commit
    assert re.fullmatch(r"[0-9a-f]{64}", result["content_digest"])

    # The digest names the content, not the directory it was checked out into.
    assert checker.check_snapshot(_clone(memory, tmp_path / "copy"), commit) == result

    done = _cli(memory, commit)
    assert (done.returncode, done.stderr) == (0, "")
    assert json.loads(done.stdout) == result
    assert _git(memory, "status", "--porcelain", "--ignored") == ""

    # An inherited Git environment (as inside a hook) cannot redirect the check.
    other = _clone(memory, tmp_path / "other")
    _edit(other, SHARED_TEXT, "Other text.")
    _commit(other)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    assert checker.check_snapshot(memory, commit) == result
    monkeypatch.delenv("GIT_DIR")

    _edit(memory, SHARED_TEXT, "Rotate the release token weekly.")
    changed = checker.check_snapshot(memory, _commit(memory))
    assert changed["content_digest"] != result["content_digest"]


# Each case damages the checkout and returns the commit the caller claims to expect.

def _wrong_commit(memory):
    approved = _head(memory)
    _edit(memory, SHARED_TEXT, "Unreviewed text.")
    _commit(memory)
    return approved


def _short_commit(memory):
    return _head(memory)[:12]


def _staged(memory):
    commit = _head(memory)
    _edit(memory, SHARED_TEXT, "Staged text.")
    _git(memory, "add", RULE)
    return commit


def _staged_then_restored(memory):
    commit = _staged(memory)
    _edit(memory, "Staged text.", SHARED_TEXT)
    return commit


def _modified(memory):
    _edit(memory, SHARED_TEXT, "Edited text.")
    return _head(memory)


def _modified_hidden_from_git(memory):
    _git(memory, "update-index", "--assume-unchanged", RULE)
    commit = _modified(memory)
    assert _git(memory, "status", "--porcelain") == ""
    return commit


def _modified_registry(memory):
    _edit(memory, '"slices": []', '"slices":  []', ".island-slices.json")
    return _head(memory)


def _deleted(memory):
    (memory / RULE).unlink()
    return _head(memory)


def _untracked_rule(memory):
    write_rule(memory / "server", "@island", "extra-rule", "src/other.py")
    return _head(memory)


def _ignored_rule(memory):
    (memory / ".git/info/exclude").write_text("extra-rule.md\n")
    commit = _untracked_rule(memory)
    assert _git(memory, "status", "--porcelain") == ""
    return commit


def _untracked_term_map(memory):
    terms = memory / "server/docs/_terms/term-map.md"
    terms.parent.mkdir()
    terms.write_text("```yaml term-map\nentries:\n  - term: token\n    definition: x\n```\n")
    return _head(memory)


def _untracked_context(memory):
    (memory / "server/CONTEXT.md").write_text("**token** - anything at all\n")
    return _head(memory)


def _extra_directory(memory):
    (memory / "server/docs/specs/empty.md").mkdir()
    return _head(memory)


def _outside_symlink(memory):
    """Same bytes through a link, so only the symlink itself is wrong."""
    outside = memory.parent / "outside.md"
    outside.write_text((memory / RULE).read_text())
    (memory / RULE).unlink()
    (memory / RULE).symlink_to(outside)
    return _head(memory)


def _committed_outside_symlink(memory):
    _outside_symlink(memory)
    return _commit(memory)


def _untracked_symlinked_directory(memory):
    outside = memory.parent / "outside"
    outside.mkdir()
    (memory / "server/docs/linked").symlink_to(outside, target_is_directory=True)
    return _head(memory)


def _symlink_stored_as_text(memory):
    """With core.symlinks=false a committed link is a plain file on disk."""
    _git(memory, "config", "core.symlinks", "false")
    oid = _git(memory, "rev-parse", f"HEAD:{RULE}").strip()
    _git(memory, "update-index", "--add", "--cacheinfo", f"120000,{oid},server/docs/link.md")
    _git(memory, "commit", "-qm", "link")
    _git(memory, "checkout", "--", "server/docs/link.md")
    return _head(memory)


def _empty_corpus(memory):
    _git(memory, "rm", "-qr", "server/docs")
    return _commit(memory)


def _no_active_rule(memory):
    _edit(memory, "status: active", "status: draft")
    return _commit(memory)


def _missing_field(memory):
    _edit(memory, "owner: test\n", "")
    return _commit(memory)


def _unparseable_frontmatter(memory):
    _edit(memory, "tags: [demo]", "tags: [demo")
    return _commit(memory)


def _registry_without_trunk(memory):
    _edit(memory, '"rules_root": "server", ', "", ".island-slices.json")
    return _commit(memory)


def _replaced_commit(memory):
    """`git replace` must not let other content stand in for the approved commit."""
    approved = _head(memory)
    _edit(memory, SHARED_TEXT, "Substituted text.")
    substitute = _commit(memory)
    _git(memory, "reset", "-q", "--soft", approved)
    _git(memory, "replace", approved, substitute)
    assert _git(memory, "status", "--porcelain") == ""
    return approved


@pytest.mark.parametrize("damage, reason", [
    (_wrong_commit, r"HEAD is [0-9a-f]{40}, expected [0-9a-f]{40}"),
    (_short_commit, r"expected commit must be a full commit id"),
    (_staged, rf"staged changes: {RULE}"),
    (_staged_then_restored, rf"staged changes: {RULE}"),
    (_modified, rf"modified tracked file: {RULE}"),
    (_modified_hidden_from_git, rf"modified tracked file: {RULE}"),
    (_modified_registry, r"modified tracked file: \.island-slices\.json"),
    (_deleted, rf"committed file is missing: {RULE}"),
    (_untracked_rule, r"untracked file: server/docs/specs/extra-rule\.md"),
    (_ignored_rule, r"ignored file: server/docs/specs/extra-rule\.md"),
    (_untracked_term_map, r"untracked file: server/docs/_terms/term-map\.md"),
    (_untracked_context, r"untracked file: server/CONTEXT\.md"),
    (_extra_directory, r"directory not in the commit: server/docs/specs/empty\.md"),
    (_outside_symlink, rf"symlink in the checkout: {RULE}"),
    (_committed_outside_symlink, rf"committed symlink or submodule: {RULE}"),
    (_untracked_symlinked_directory, r"symlink in the checkout: server/docs/linked"),
    (_symlink_stored_as_text, r"committed symlink or submodule: server/docs/link\.md"),
    (_empty_corpus, r"empty corpus: no committed Markdown under server/docs"),
    (_no_active_rule, r"no active rule under server/docs"),
    (_missing_field, r"server/ failed validation:.*missing required field 'owner'"),
    (_unparseable_frontmatter, r"server/ failed validation:.*frontmatter parse failure"),
    (_registry_without_trunk, r"trunk registry does not set rules_root to server"),
    (_replaced_commit, rf"staged changes: {RULE}"),
])
def test_snapshot_refuses_extra_inputs(memory, damage, reason):
    expected = damage(memory)
    with pytest.raises(checker.SnapshotError) as refusal:
        checker.check_snapshot(memory, expected)
    assert re.match(reason, str(refusal.value), re.DOTALL), str(refusal.value)


@pytest.mark.parametrize("damage", [
    lambda text: text.replace("---\n", "--\n", 1),
    lambda text: "\ufeff" + text,
    lambda text: text.split("---\n", 2)[2],
], ids=["damaged-delimiter", "byte-order-mark", "no-frontmatter"])
def test_committed_rule_the_server_cannot_load_is_refused(memory, damage):
    """The valid active rule beside it must not let the lost one go unnoticed."""
    rule = write_rule(memory / "server", "@island", "second-rule", "src/other.py")
    rule.write_text(damage(rule.read_text()), encoding="utf-8")
    with pytest.raises(checker.SnapshotError) as refusal:
        checker.check_snapshot(memory, _commit(memory))
    assert str(refusal.value) == (
        "the server cannot load: server/docs/specs/second-rule.md")


def test_spec_source_documents_need_no_frontmatter(memory):
    for rel in ("docs/adr/0001-tokens.md", "docs/superpowers/plans/rotation.md"):
        path = memory / "server" / rel
        path.parent.mkdir(parents=True)
        path.write_text("# Notes\n")
    commit = _commit(memory)
    assert checker.check_snapshot(memory, commit)["memory_commit"] == commit


def test_cli_refusal_exits_1_with_the_reason(memory):
    done = _cli(memory, _ignored_rule(memory))
    assert (done.returncode, done.stdout) == (1, "")
    assert done.stderr == "snapshot refused: ignored file: server/docs/specs/extra-rule.md\n"


def test_a_check_that_cannot_run_is_a_refusal(memory, tmp_path, monkeypatch):
    commit = _head(memory)
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(checker.SnapshotError, match="not a Git checkout"):
        checker.check_snapshot(plain, commit)
    with pytest.raises(checker.SnapshotError, match="not the top of a Git checkout"):
        checker.check_snapshot(memory / "server", commit)
    monkeypatch.setenv("PATH", str(plain))
    with pytest.raises(checker.SnapshotError, match="git is not available"):
        checker.check_snapshot(memory, commit)


@pytest.mark.parametrize("change, reason", [
    (_untracked_rule, r"untracked file: "),
    (_modified, r"modified tracked file: "),
    (_wrong_commit, r"HEAD is "),
])
def test_change_during_validation_is_refused(memory, monkeypatch, change, reason):
    commit = _head(memory)
    validate = checker._validate

    def validate_then_change(*args):
        validate(*args)
        change(memory)

    monkeypatch.setattr(checker, "_validate", validate_then_change)
    with pytest.raises(checker.SnapshotError, match=reason):
        checker.check_snapshot(memory, commit)


def test_refused_checkouts_would_otherwise_look_complete(memory, tmp_path):
    """Why the preflight exists: the live server does not flag either case."""
    registry = _consumer(tmp_path, "app", "App deploys.", memory / "server")
    commit = _head(memory)

    async def answer(path):
        async with _session(registry) as call:
            return await _resolve(call, path)

    _ignored_rule(memory)
    extra = asyncio.run(answer("src/other.py"))
    assert _keys(extra) == [("@island", "extra-rule")] and not extra["partial"]
    with pytest.raises(checker.SnapshotError, match="ignored file"):
        checker.check_snapshot(memory, commit)
    (memory / "server/docs/specs/extra-rule.md").unlink()

    _deleted(memory)
    missing = asyncio.run(answer("src/shared.py"))
    assert missing["results"] == [] and not missing["partial"]
    with pytest.raises(checker.SnapshotError, match="committed file is missing"):
        checker.check_snapshot(memory, commit)


def _bind(registry, snapshot, commit):
    """Select a snapshot for the next session, only after it passes the check."""
    checker.check_snapshot(snapshot, commit)
    data = json.loads(registry.read_text())
    data["rules_root"] = str(snapshot / "server")
    registry.write_text(json.dumps(data))


async def _rollback(registry, m1, m2, broken):
    first = "## Contract\nRotate the release token after every deploy."
    second = "## Contract\nRotate the release token before every deploy."
    first_commit, second_commit = _head(m1), _head(m2)

    async def shared_text(call):
        return await _contract(call, "@island", "server-rules")

    _bind(registry, m1, first_commit)
    async with _session(registry) as old:
        assert await shared_text(old) == first

        selected = registry.read_text()
        with pytest.raises(checker.SnapshotError, match="missing required field 'owner'"):
            _bind(registry, broken, _head(broken))
        assert registry.read_text() == selected

        _bind(registry, m2, second_commit)
        async with _session(registry) as new:
            assert await shared_text(new) == second
            assert await shared_text(old) == first

    _bind(registry, m1, first_commit)
    async with _session(registry) as rolled_back:
        assert await shared_text(rolled_back) == first


def test_reader_rollback(tmp_path):
    m1 = tmp_path / "snapshots/m1"
    _shared_memory(m1)
    m2 = _clone(m1, tmp_path / "snapshots/m2")
    _edit(m2, "after every deploy", "before every deploy")
    _commit(m2)
    broken = _clone(m2, tmp_path / "snapshots/broken")
    _missing_field(broken)
    registry = _consumer(tmp_path, "app", "App deploys.", m1 / "server")
    before = checker.check_snapshot(m1, _head(m1))

    asyncio.run(_rollback(registry, m1, m2, broken))

    assert checker.check_snapshot(m1, _head(m1)) == before
