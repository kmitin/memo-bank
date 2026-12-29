"""A shared memory checkout is read only when it is exactly an approved commit."""
import asyncio
import importlib.util
import json
import re
import subprocess
import sys
import tempfile

import pytest

from conftest import write_rule
import memo_bank as mb
import memory_snapshot as checker
import project_config
from test_shared_trunk import (ROOT, _consumer, _contract, _git, _keys, _resolve,
                               _session, _shared_memory)

SCRIPT = ROOT / "scripts/check_memory_snapshot.py"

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


def _cli(root, commit, *options):
    return subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), "--commit", commit,
                           *options], capture_output=True, text=True)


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
        corpus = validate(*args)
        change(memory)
        return corpus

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


# --- Required rules: an approved commit must still carry the rules it is read for.

REQUIRED = ["server-rules"]


def _set_status(status):
    def damage(memory):
        """The required rule stops governing while another active rule remains."""
        _edit(memory, "status: active", f"status: {status}")
        write_rule(memory / "server", "@island", "other-rule", "src/other.py")
        return _commit(memory)
    return damage


def _removed_rule(memory):
    _git(memory, "rm", "-q", RULE)
    write_rule(memory / "server", "@island", "other-rule", "src/other.py")
    return _commit(memory)


def _valid_until(day):
    def damage(memory):
        """The required rule keeps `status: active` but carries an end date."""
        _edit(memory, "status: active", f"status: active\nvalid_until: {day}")
        write_rule(memory / "server", "@island", "other-rule", "src/other.py")
        return _commit(memory)
    return damage


def _unchanged(memory):
    return _head(memory)


@pytest.mark.parametrize("damage, required, reason", [
    (_set_status("draft"), REQUIRED, r"server-rules \(status draft\)"),
    (_set_status("deprecated"), REQUIRED, r"server-rules \(status deprecated\)"),
    (_set_status("superseded"), REQUIRED, r"server-rules \(status superseded\)"),
    (_removed_rule, REQUIRED, r"server-rules \(missing\)"),
    (_valid_until("2020-01-01"), REQUIRED, r"server-rules \(expired, valid_until 2020-01-01\)"),
    (_unchanged, ["absent-rule"], r"absent-rule \(missing\)"),
    (_unchanged, ["token-history"], r"token-history \(kind archive\)"),
    (_unchanged, ["server-rules", "absent-rule"], r"absent-rule \(missing\)"),
    (_set_status("draft"), ["absent-rule", "server-rules", "other-rule"],
     r"absent-rule \(missing\), server-rules \(status draft\)"),
], ids=["draft", "deprecated", "superseded", "removed", "expired", "missing", "archive",
        "one-of-two-missing", "every-failure-named"])
def test_required_rule_must_be_active_in_the_snapshot(memory, damage, required, reason):
    commit = damage(memory)
    with pytest.raises(checker.SnapshotError) as refusal:
        checker.check_snapshot(memory, commit, required)
    assert re.fullmatch(rf"required rule not active under server/docs: {reason}",
                        str(refusal.value)), str(refusal.value)


def test_unrelated_active_rule_does_not_stand_in_for_a_required_one(memory, tmp_path):
    """The reported case: the exact HEAD is clean, yet the shared path has no rule."""
    approved = checker.check_snapshot(memory, _head(memory), REQUIRED)
    assert approved == checker.check_snapshot(memory, _head(memory))
    registry = _consumer(tmp_path, "app", "App deploys.", memory / "server")
    commit = _set_status("draft")(memory)

    async def shared_path():
        async with _session(registry) as call:
            return await _resolve(call, "src/shared.py")

    assert asyncio.run(shared_path())["results"] == []
    # Without a required id the check asks only for some active rule.
    assert checker.check_snapshot(memory, commit)["memory_commit"] == commit
    assert _cli(memory, commit).returncode == 0

    done = _cli(memory, commit, "--require-rule", "server-rules", "--require-rule", "other-rule")
    assert (done.returncode, done.stdout) == (1, "")
    assert done.stderr == ("snapshot refused: required rule not active under server/docs: "
                           "server-rules (status draft)\n")
    passing = _cli(memory, commit, "--require-rule", "other-rule")
    assert (passing.returncode, passing.stderr) == (0, "")
    assert json.loads(passing.stdout)["memory_commit"] == commit


def test_required_rule_with_a_future_end_date_passes(memory):
    commit = _valid_until("2999-01-01")(memory)
    assert checker.check_snapshot(memory, commit, REQUIRED)["memory_commit"] == commit


@pytest.mark.parametrize("required", ["server-rules", [""], [" "], [None], [7]])
def test_malformed_required_ids_are_refused(memory, required):
    with pytest.raises(checker.SnapshotError, match="required rule id"):
        checker.check_snapshot(memory, _head(memory), required)


def test_script_exposes_the_same_check():
    spec = importlib.util.spec_from_file_location("check_memory_snapshot", SCRIPT)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    assert script.check_snapshot is checker.check_snapshot
    assert script.SnapshotError is checker.SnapshotError
    assert script.main is checker.main


# --- `memobank serve --federation` with a pinned shared root.

TOOL_NAMES = ["docs.list", "docs.get", "docs.get_section", "docs.search_live",
              "docs.search_archive", "docs.resolve_path", "docs.resolve_term",
              "docs.compose_context"]
REFUSED = "shared memory snapshot refused, not serving: "


def _configure(registry, **changes):
    data = json.loads(registry.read_text())
    data.update(changes)
    registry.write_text(json.dumps(data))


def _pin(registry, commit, required=REQUIRED):
    _configure(registry, memory_snapshot={"commit": commit,
                                          "required_rule_ids": list(required)})


def _serve(registry, *options):
    """Start the server with no client: it stops at once, refused or not."""
    return subprocess.run(
        [sys.executable, str(ROOT / "cli.py"), "serve", "--federation", str(registry), *options],
        capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)


@pytest.fixture
def app(memory, tmp_path):
    return _consumer(tmp_path, "app", "App deploys.", memory / "server")


def test_pinned_snapshot_serves_all_tools(memory, app):
    _pin(app, _head(memory))
    listed = _serve(app, "--list-tools")
    assert listed.returncode == 0, listed.stderr
    assert listed.stdout.split() == TOOL_NAMES
    assert f"shared memory verified at {_head(memory)}" in listed.stderr
    assert _git(memory, "status", "--porcelain", "--ignored") == ""

    async def answers():
        async with _session(app) as call:
            return await _resolve(call, "src/deploy.py"), await _resolve(call, "src/shared.py")

    deploy, shared = asyncio.run(answers())
    assert _keys(deploy) == [("umbrella", "deploy"), ("@island", "server-rules")]
    assert _keys(shared) == [("@island", "server-rules")]
    assert not deploy["partial"] and not shared["partial"]


@pytest.mark.parametrize("damage, reason", [
    (_wrong_commit, "HEAD is "),
    (_staged, f"staged changes: {RULE}"),
    (_modified, f"modified tracked file: {RULE}"),
    (_modified_hidden_from_git, f"modified tracked file: {RULE}"),
    (_deleted, f"committed file is missing: {RULE}"),
    (_untracked_rule, "untracked file: server/docs/specs/extra-rule.md"),
    (_ignored_rule, "ignored file: server/docs/specs/extra-rule.md"),
    (_missing_field, "server/ failed validation:"),
    (_set_status("draft"),
     "required rule not active under server/docs: server-rules (status draft)"),
    (_removed_rule, "required rule not active under server/docs: server-rules (missing)"),
    (_valid_until("2020-01-01"), "required rule not active under server/docs: "
                                 "server-rules (expired, valid_until 2020-01-01)"),
])
def test_startup_refuses_a_checkout_that_is_not_the_pinned_snapshot(memory, app, damage, reason):
    _pin(app, damage(memory))
    for options in ((), ("--list-tools",)):
        done = _serve(app, *options)
        assert (done.returncode, done.stdout) == (1, ""), done.stderr
        assert REFUSED + reason in done.stderr


def test_local_rule_with_the_same_id_does_not_satisfy_the_pin(memory, app, tmp_path):
    write_rule(tmp_path / "app", "umbrella", "server-rules", "src/shared.py")
    _pin(app, _set_status("draft")(memory))
    done = _serve(app)
    assert (done.returncode, done.stdout) == (1, ""), done.stderr
    assert REFUSED + "required rule not active under server/docs: server-rules (status draft)" \
        in done.stderr

    _pin(app, _head(memory), ["deploy"])  # a local id is not a shared rule either
    done = _serve(app)
    assert done.returncode == 1 and "deploy (missing)" in done.stderr


def _outside_checkout(memory, tmp_path):
    """The same files, but not in the checkout that holds the approved commit."""
    import shutil
    copy = tmp_path / "copied" / "server"
    shutil.copytree(memory / "server", copy)
    return copy


@pytest.mark.parametrize("rules_root, reason", [
    (lambda memory, tmp_path: memory / "server/docs", "rules_root must be the server/ directory"),
    (lambda memory, tmp_path: memory, "rules_root must be the server/ directory"),
    (_outside_checkout, "Git checkout"),
    (lambda memory, tmp_path: tmp_path / "absent/server", "Git checkout"),
], ids=["inside-server", "checkout-top", "copy-outside-git", "missing"])
def test_pinned_rules_root_must_be_the_verified_server_root(memory, app, tmp_path,
                                                             rules_root, reason):
    _pin(app, _head(memory))
    _configure(app, rules_root=str(rules_root(memory, tmp_path)))
    done = _serve(app)
    assert (done.returncode, done.stdout) == (1, ""), done.stderr
    assert REFUSED in done.stderr and reason in done.stderr


@pytest.mark.parametrize("pin", [
    None, "0" * 40, [], {},
    {"commit": "0" * 40},
    {"required_rule_ids": REQUIRED},
    {"commit": "abc1234", "required_rule_ids": REQUIRED},
    {"commit": "HEAD", "required_rule_ids": REQUIRED},
    {"commit": "0" * 40, "required_rule_ids": []},
    {"commit": "0" * 40, "required_rule_ids": "server-rules"},
    {"commit": "0" * 40, "required_rule_ids": ["server-rules", "server-rules"]},
    {"commit": "0" * 40, "required_rule_ids": ["server-rules", ""]},
    {"commit": "0" * 40, "required_rule_ids": REQUIRED, "enforce": False},
])
def test_malformed_pin_stops_the_server(memory, app, pin):
    """A pin that cannot be read must not be taken for no pin."""
    _configure(app, memory_snapshot=pin)
    done = _serve(app)
    assert (done.returncode, done.stdout) == (1, "")
    assert REFUSED + "memory_snapshot" in done.stderr
    assert "Traceback" not in done.stderr


def test_pin_without_rules_root_stops_the_server(memory, tmp_path):
    registry = _consumer(tmp_path, "control", "Control deploys by hand.")
    _pin(registry, _head(memory))
    done = _serve(registry)
    assert (done.returncode, done.stdout) == (1, "")
    assert REFUSED + "memory_snapshot needs rules_root" in done.stderr
    assert "Traceback" not in done.stderr


def test_pinned_corpus_is_never_reloaded(memory, app):
    _pin(app, _head(memory))
    config = project_config.load(app)
    result, shared = checker.verified_shared_corpus(config)
    assert result == checker.check_snapshot(memory, _head(memory), REQUIRED)
    fed = mb.load_federation(config.slices, {checker.TRUNK: shared})
    assert fed.unreachable == []

    _ignored_rule(memory)
    _modified(memory)
    assert fed.reload_if_stale() == []
    assert fed.slices["@island"] is shared
    assert _keys(mb.fed_resolve_path(fed, "src/other.py", "umbrella")) == []
    assert SHARED_TEXT in mb.fed_get(fed, "server-rules", "@island")["body"]
    with pytest.raises(checker.SnapshotError, match="ignored file|modified tracked file"):
        checker.verified_shared_corpus(config)


def test_held_rules_are_the_compared_bytes(memory, app, monkeypatch):
    """A file edited and restored while the check runs is clean before and after it.
    What the session holds must still be the commit's text, under the real path."""
    _pin(app, _head(memory))
    doc = memory / RULE
    reviewed = doc.read_bytes()
    load = mb.load_corpus

    def load_while_edited(*args, **kwargs):
        doc.write_bytes(reviewed.replace(SHARED_TEXT.encode(), b"Unreviewed text."))
        try:
            return load(*args, **kwargs)
        finally:
            doc.write_bytes(reviewed)

    monkeypatch.setattr(mb, "load_corpus", load_while_edited)
    result, shared = checker.verified_shared_corpus(project_config.load(app))
    held = shared.by_id["server-rules"]
    assert result["memory_commit"] == _head(memory)
    assert SHARED_TEXT in held.body and "Unreviewed" not in held.body
    assert held.abs_path == doc and held.corpus_root == memory / "server"
    assert shared.corpora == {"@island": memory / "server"}


def test_private_copy_is_removed_after_a_pass_and_after_a_refusal(memory, tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    checker.check_snapshot(memory, _head(memory), REQUIRED)
    with pytest.raises(checker.SnapshotError, match="failed validation"):
        checker.check_snapshot(memory, _missing_field(memory))
    assert list(scratch.iterdir()) == []


def test_trunk_registry_names_the_served_root_by_a_relative_path(memory):
    """The check reads a copy, so a path that only holds in one directory is refused."""
    registry = memory / checker.REGISTRY
    data = json.loads(registry.read_text())
    data["rules_root"] = str(memory / "server")
    registry.write_text(json.dumps(data))
    with pytest.raises(checker.SnapshotError,
                       match="trunk registry does not set rules_root to server"):
        checker.check_snapshot(memory, _commit(memory))


def test_validation_refusal_names_the_file_in_the_checkout(memory):
    commit = _missing_field(memory)
    with pytest.raises(checker.SnapshotError) as refusal:
        checker.check_snapshot(memory, commit)
    assert f"{memory / RULE}: missing required field 'owner'" in str(refusal.value)


async def _held(registry, memory, tmp_path):
    reviewed = "## Contract\n" + SHARED_TEXT

    async def shared_answers(call):
        return ([await _resolve(call, path) for path in ("src/deploy.py", "src/shared.py")],
                await _contract(call, "@island", "server-rules"),
                (await call("search_live", query="unreviewed"))["results"],
                (await call("list", subproject="@island"))["results"])

    async with _session(registry) as call:
        before = await shared_answers(call)
        assert before[1] == reviewed
        assert (await _resolve(call, "src/other.py"))["results"] == []

        # Uncommitted and ignored changes after the check.
        _ignored_rule(memory)
        _edit(memory, SHARED_TEXT, "Unreviewed text.")
        assert await shared_answers(call) == before
        assert (await _resolve(call, "src/other.py"))["results"] == []

        # The same changes committed: HEAD is no longer the approved commit.
        (memory / ".git/info/exclude").write_text("")
        _commit(memory)
        assert await shared_answers(call) == before
        assert (await _resolve(call, "src/other.py"))["results"] == []

        # The checkout disappears: the verified rules stay, and stay complete.
        memory.rename(tmp_path / "memory-offline")
        try:
            assert await shared_answers(call) == before
            assert not (await _resolve(call, "src/shared.py"))["partial"]
        finally:
            (tmp_path / "memory-offline").rename(memory)

        # The consumer's own rules still reload without a restart.
        write_rule(tmp_path / "app", "umbrella", "other", "src/other.py")
        local = tmp_path / "app/docs/specs/deploy.md"
        local.write_text(local.read_text().replace("App deploys.", "App deploys twice."))
        other = await _resolve(call, "src/other.py")
        assert _keys(other) == [("umbrella", "other")] and not other["partial"]
        assert await _contract(call, "umbrella", "deploy") == "## Contract\nApp deploys twice."
        assert await _contract(call, "@island", "server-rules") == reviewed
        deploy = await _resolve(call, "src/deploy.py")
        assert _keys(deploy) == [("umbrella", "deploy"), ("@island", "server-rules")]


def test_changes_after_start_are_not_served_from_a_pinned_snapshot(memory, app, tmp_path):
    approved = _head(memory)
    _pin(app, approved)
    asyncio.run(_held(app, memory, tmp_path))

    # A new session sees the changed checkout and is refused.
    done = _serve(app)
    assert (done.returncode, done.stdout) == (1, ""), done.stderr
    assert REFUSED + f"HEAD is {_head(memory)}, expected {approved}" in done.stderr
