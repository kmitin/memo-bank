"""Two projects read one reviewed shared rule; an unrelated control never does."""
import asyncio
from contextlib import asynccontextmanager
import json
import subprocess
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from conftest import write_rule
import coverage_loop
import doc_validator

ROOT = Path(__file__).resolve().parents[1]
MARKER = "quillfeather"
CODE = ["src/deploy.py", "src/shared.py", "src/other.py"]
LOCAL_AND_SHARED = [("umbrella", "deploy"), ("@island", "server-rules")]


def _git(repo, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=t@example.invalid",
         "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=repo, check=True, capture_output=True, text=True).stdout


def _shared_memory(root):
    """A real checkout with one commit: an active rule and an archived note."""
    rule = write_rule(root / "server", "@island", "server-rules", "src/deploy.py")
    rule.write_text(rule.read_text()
                    .replace("['src/deploy.py']", "['src/deploy.py', 'src/shared.py']")
                    .replace("Contract for @island / server-rules",
                             "Rotate the release token after every deploy."))
    archive = root / "server/docs/archive/token-history.md"
    archive.parent.mkdir(parents=True)
    archive.write_text(f"""---
id: token-history
kind: archive
title: token history
subproject: '@island'
owner: test
status: landed
indexed: false
tags: [demo]
related: []
last_reviewed: 2026-01-01
applies_to: []
feature: release-token
date: 2026-01-01
produced: []
superseded_by: null
---
## History
The {MARKER} rotation was done by hand.
""")
    (root / ".island-slices.json").write_text(json.dumps(
        {"island": "memory", "version": 1, "rules_root": "server", "slices": []}))
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "shared rule")


def _consumer(base, name, contract, rules_root=None):
    """A project repository plus its private registry, kept outside the checkout."""
    repo = base / name
    rule = write_rule(repo, "umbrella", "deploy", "src/deploy.py")
    rule.write_text(rule.read_text().replace("Contract for umbrella / deploy", contract))
    (repo / "src").mkdir()
    for path in CODE:
        (repo / path).write_text("")
    _git(repo, "init", "-q")
    _git(repo, "add", ".")

    registry = base / "private" / name / "registry.json"
    registry.parent.mkdir(parents=True)
    data = {"island": name, "version": 1,
            "slices": [{"name": "umbrella", "root": str(repo)}]}
    if rules_root:
        data["rules_root"] = str(rules_root)
    registry.write_text(json.dumps(data))
    return registry


@pytest.fixture
def trunk(tmp_path):
    memory = tmp_path / "memory"
    _shared_memory(memory)
    shared = memory / "server"
    return dict(
        memory=memory,
        app=_consumer(tmp_path, "app", "App deploys from its release branch.", shared),
        server=_consumer(tmp_path, "server", "Server deploys behind a canary.", shared),
        control=_consumer(tmp_path, "control", "Control deploys by hand."),
    )


@asynccontextmanager
async def _session(registry):
    """One MCP client talking to its own server process."""
    params = StdioServerParameters(command=sys.executable, args=[
        str(ROOT / "cli.py"), "serve", "--federation", str(registry)])
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(tool, **args):
            response = await client.call_tool("docs." + tool, args)
            assert not response.isError, response.content
            return json.loads(response.content[0].text)

        yield call


async def _resolve(call, path):
    return await call("resolve_path", path=path, slice="umbrella")


def _keys(answer):
    return [(h["corpus"], h["id"]) for h in answer["results"]]


async def _contract(call, corpus, id):
    section = await call("get_section", corpus=corpus, id=id, section="Contract")
    return section["body"]


async def _matrix(trunk):
    async with _session(trunk["app"]) as app, _session(trunk["server"]) as server, \
            _session(trunk["control"]) as control:
        local, inherited = [], []
        for call in (app, server):
            answer = await _resolve(call, "src/deploy.py")
            assert _keys(answer) == LOCAL_AND_SHARED
            assert answer["coverage"] == "project" and not answer["partial"]
            local.append(await _contract(call, "umbrella", "deploy"))
            inherited.append(await _contract(call, "@island", "server-rules"))

            only_shared = await _resolve(call, "src/shared.py")
            assert _keys(only_shared) == [("@island", "server-rules")]
            assert only_shared["coverage"] == "shared_only" and not only_shared["partial"]
            unmatched = await _resolve(call, "src/other.py")
            assert unmatched["results"] == [] and unmatched["coverage"] == "uncovered"

            # The positive side of every route the control is denied below.
            live = await call("search_live", query="rotate release token")
            assert ("@island", "server-rules") in _keys(live)
            archive = await call("search_archive", query=MARKER)
            assert _keys(archive) == [("@island", "token-history")]
            assert (await call("get", id="server-rules"))["corpus"] == "@island"

        assert local == ["## Contract\nApp deploys from its release branch.",
                         "## Contract\nServer deploys behind a canary."]
        assert inherited == ["## Contract\nRotate the release token after every deploy."] * 2

        deploy = await _resolve(control, "src/deploy.py")
        assert _keys(deploy) == [("umbrella", "deploy")] and not deploy["partial"]
        shared_path = await _resolve(control, "src/shared.py")
        assert shared_path["results"] == [] and shared_path["coverage"] == "uncovered"
        live = await control("search_live", query="rotate release token")
        assert live["results"] == [] and live["drafts"] == []
        assert live["archive_matches"] == 0
        assert (await control("search_archive", query=MARKER))["results"] == []
        for id in ("server-rules", "token-history"):
            for selector in ({}, {"corpus": "@island"}):
                assert "not found" in (await control("get", id=id, **selector))["error"]


def test_shared_rule_matrix(trunk):
    assert doc_validator.main([str(trunk["memory"] / "server")]) == 0
    asyncio.run(_matrix(trunk))
    assert _git(trunk["memory"], "rev-list", "--count", "HEAD").strip() == "1"
    assert _git(trunk["memory"], "status", "--porcelain") == ""


def _staged_coverage(registry):
    return coverage_loop.run(registry, None, True, registry.parent / "backlog.json")


def _backlog(registry):
    return json.loads((registry.parent / "backlog.json").read_text())["entries"]


async def _outage(trunk, tmp_path):
    memory, offline = trunk["memory"], tmp_path / "memory-offline"
    consumers = [trunk["app"], trunk["server"]]
    async with _session(consumers[0]) as app, _session(consumers[1]) as server:
        sessions = [app, server]
        before = [await _resolve(call, "src/deploy.py") for call in sessions]
        assert [_keys(a) for a in before] == [LOCAL_AND_SHARED] * 2

        recorded = []
        for registry in consumers:
            report = _staged_coverage(registry)
            assert report["incomplete"] == {}
            assert report["added"] == ["src/other.py", "src/shared.py"]
            recorded.append(_backlog(registry))

        memory.rename(offline)
        try:
            # A new local rule would clear src/other.py from a complete answer.
            write_rule(tmp_path / "app", "umbrella", "other", "src/other.py")
            for call, registry, entries in zip(sessions, consumers, recorded, strict=True):
                for path in CODE:
                    answer = await _resolve(call, path)
                    assert answer["partial"] is True
                    assert answer["coverage"] == "incomplete"
                    assert answer["unavailable"] == ["@island"]
                assert _keys(await _resolve(call, "src/deploy.py")) == [("umbrella", "deploy")]
                assert (await call("search_live", query="rotate release token"))["partial"]
                assert (await call("search_archive", query=MARKER))["partial"]
                missing = await call("get", corpus="@island", id="server-rules")
                assert "not found" in missing["error"] and missing["partial"]

                report = _staged_coverage(registry)
                assert report["incomplete"] == {"umbrella": "unavailable: @island"}
                assert report["added"] == report["incremented"] == report["removed"] == []
                assert _backlog(registry) == entries
        finally:
            offline.rename(memory)

        for call, earlier in zip(sessions, before, strict=True):
            recovered = await _resolve(call, "src/deploy.py")
            for key in ("results", "coverage", "partial", "unavailable"):
                assert recovered[key] == earlier[key]
        report = _staged_coverage(trunk["app"])
        assert report["incomplete"] == {}
        assert report["removed"] == ["src/other.py"]
        assert [e["path"] for e in _backlog(trunk["app"])] == ["src/shared.py"]


def test_missing_trunk_preserves_backlog(trunk, tmp_path):
    asyncio.run(_outage(trunk, tmp_path))
