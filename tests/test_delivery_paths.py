"""Release acceptance checks using only synthetic data and local subprocesses."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from conftest import make_registry, write_rule
import benchmark_time_to_context as benchmark
from coverage_backlog import LocalBacklogStore, Miss
import coverage_loop
import doc_validator
import memo_bank as mb

ROOT = Path(__file__).resolve().parents[1]


def test_generated_paths(tmp_path):
    subprocess.run([sys.executable, ROOT / "eval/context-cost-ab/make_corpus.py",
                    "--target", tmp_path, "--specs", "120", "--seed", "7"], check=True)
    expected = json.loads((tmp_path / "manifest.json").read_text())
    assert len(expected) == 120
    registry = tmp_path / ".island-slices.json"
    for indexed in (False, True):
        if indexed:
            assert doc_validator.main([str(tmp_path), "--index",
                                       str(tmp_path / "docs/index.json")]) == 0
        start = time.perf_counter()
        fed = mb.load_federation(mb.parse_registry(registry))
        loaded = time.perf_counter()
        for row in expected:
            assert fed.reload_if_stale() == []
            result = mb.fed_resolve_path(fed, row["path"])
            assert result["results"][0]["id"] == row["spec"]
        elapsed = time.perf_counter() - loaded
        print(f"index={indexed}: 120/120, load {(loaded-start)*1000:.1f} ms, "
              f"mean lookup with reload check {elapsed*1000/120:.1f} ms")


def test_generated_paths_edit_context(tmp_path):
    subprocess.run([sys.executable, ROOT / "eval/context-cost-ab/make_corpus.py",
                    "--target", tmp_path, "--specs", "120", "--seed", "7"], check=True)
    expected = json.loads((tmp_path / "manifest.json").read_text())
    fed = mb.load_federation(mb.parse_registry(tmp_path / ".island-slices.json"))
    corpus = mb.load_corpus([("umbrella", tmp_path)])
    first_ids = first_contracts = 0
    for row in expected:
        source = (tmp_path / f"docs/specs/{row['spec']}.md").read_text()
        for compose, ctx in ((mb.fed_compose_context, fed), (mb.tool_compose_context, corpus)):
            general = compose(ctx, path=row["path"])
            assert compose(ctx, path=row["path"], purpose="general") == general
            assert [(s["id"], s["section"]) for s in general["sections"]] == [
                (row["spec"], "Problem")]

            edit = compose(ctx, path=row["path"], purpose="edit")
            assert [s["section"] for s in edit["sections"]] == [
                "Contract", "Restrictions (admissibility)"]
            first_ids += edit["sections"][0]["id"] == row["spec"]
            first_contracts += edit["sections"][0]["body"].startswith("## Contract\n")

            # Enough for everything, one token short, Contract alone, one short of that.
            contract, both = edit["sections"][0]["tokens"], edit["used_tokens"]
            for budget, count in ((both, 2), (both - 1, 1), (contract, 1), (contract - 1, 0)):
                answer = compose(ctx, path=row["path"], purpose="edit", budget_tokens=budget)
                sections = answer.get("sections", [])
                assert len(sections) == count
                assert sum(mb._estimate_tokens(s["body"]) for s in sections) <= budget
                assert all(s["body"] + "\n\n## " in source for s in sections)
                assert [r["id"] for r in answer["references"]] == [row["spec"]]
                left_out = answer["omitted_for_budget"] if count else answer["candidates"]
                assert left_out == ([] if count == 2 else [row["spec"]])
    assert (first_ids, first_contracts) == (240, 240)  # 120 paths, federated and direct


def _stage(registry, paths):
    root = registry.parent
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).touch()
    subprocess.run(["git", "add", "."], cwd=root, check=True)


def _check(registry, tasks, expected_status, expected_counts):
    fed = mb.load_federation(mb.parse_registry(registry))
    report = benchmark.run(fed, [(name, path, "edit") for name, path in tasks])
    assert [r["coverage"] for r in report["rows"]] == expected_status
    assert [r["n_candidates"] for r in report["rows"]] == expected_counts
    store = registry.parent / ".memobank-backlog.json"
    coverage = coverage_loop.run(registry, None, True, store)
    for (name, _), status in zip(tasks, expected_status, strict=True):
        assert (name in coverage["incomplete"]) == (status == "incomplete")
    return json.loads(store.read_text())["entries"]


async def _exercise(registry, paths, counts):
    params = StdioServerParameters(command=sys.executable, args=[
        str(ROOT / "cli.py"), "serve", "--federation", str(registry)])
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()
        assert len((await client.list_tools()).tools) == 8

        async def call(tool, **args):
            response = await client.call_tool("docs." + tool, args)
            assert not response.isError, response.content
            return json.loads(response.content[0].text)

        for path, count in zip(paths, counts, strict=True):
            result = await call("resolve_path", path=path)
            assert not result["partial"] and len(result["results"]) == count
            for hit in result["results"]:
                source = dict(corpus=hit["corpus"], id=hit["id"])
                doc = await call("get", **source)
                section = await call("get_section", section="Contract", **source)
                assert section["body"] == doc["body"]
                assert doc["body"] in (registry.parent / hit["document_path"]).read_text()
            if count == 6:
                explicit = await call("resolve_path", path="src/retry.py", slice="refunds")
                assert explicit == result and result["results"][0]["id"] == "retry-id"
                bundle = await call("compose_context", path=path, budget_tokens=1)
                assert bundle["references"] == result["results"]
                edit = await call("compose_context", path=path, purpose="edit")
                assert edit["references"] == result["results"]
                assert [(s["corpus"], s["id"], s["section"]) for s in edit["sections"]] == [
                    (hit["corpus"], hit["id"], "Contract") for hit in result["results"]]
                refused = await client.call_tool("docs.compose_context",
                                                 dict(path=path, purpose="review"))
                assert refused.isError

        work = registry.parent.parent / "work"
        offline = work.with_name("offline")
        work.rename(offline)
        try:
            assert (await call("resolve_path", path=paths[0]))["unavailable"] == ["@environment"]
        finally:
            offline.rename(work)
        assert not (await call("resolve_path", path=paths[0]))["partial"]

        # Fail just the API source, leaving the nested Refunds corpus readable.
        api = registry.parent / "checkout/api/docs/specs/validate-request.md"
        if api.exists():
            saved = api.read_bytes()
            api.write_text("---\ninvalid: [\n---\n")
            try:
                for path in paths:
                    result = await call("resolve_path", path=path)
                    expected = ["api"] if path.startswith("checkout/api/") else []
                    assert result["unavailable"] == expected
                    assert result["partial"] == bool(expected)
            finally:
                api.write_bytes(saved)
            assert len((await call("resolve_path", path=paths[0]))["results"]) == 6


def test_two_islands_over_stdio(commerce_path, tmp_path):
    analytics = make_registry(tmp_path / "analytics", [("reports", ".", None)],
                              environment_rules_root="../work")
    paths = ["checkout/api/refunds/src/retry.py", "checkout/api/refunds/src/read.py",
             "checkout/web/src/retry.py", "catalog/src/retry.py"]
    tasks = [("refunds", "src/retry.py"), ("refunds", "src/read.py"),
             ("web", "src/retry.py"), ("catalog", "src/retry.py")]
    reports = [("reports", "src/retry.py")]
    _stage(commerce_path, paths)
    _stage(analytics, ["src/retry.py"])
    asyncio.run(_exercise(commerce_path, paths, [6, 5, 3, 2]))
    asyncio.run(_exercise(analytics, ["src/retry.py"], [1]))
    gaps = _check(commerce_path, tasks, ["project"] * 3 + ["shared_only"], [6, 5, 3, 2])
    assert [g["slice"] for g in gaps] == ["catalog"]
    opening = _check(analytics, reports, ["shared_only"], [1])
    assert [g["slice"] for g in opening] == ["reports"]
    (tmp_path / "work").rename(tmp_path / "offline")
    assert _check(analytics, reports, ["incomplete"], [0]) == opening
    assert _check(commerce_path, tasks, ["incomplete"] * 4, [5, 4, 2, 1]) == gaps
    (tmp_path / "offline").rename(tmp_path / "work")
    root = commerce_path.parent
    write_rule(root / "catalog", "catalog", "catalog-spec")
    assert not _check(commerce_path, tasks, ["project"] * 4, [6, 5, 3, 3])
    assert _check(analytics, reports, ["shared_only"], [1])[0]["slice"] == "reports"
    store = LocalBacklogStore(root / ".memobank-backlog.json")
    store.reconcile([Miss("src/retry.py", "refunds")], [])
    original = json.loads(store.store_path.read_text())["entries"]
    api = root / "checkout/api"
    api.rename(tmp_path / "api-offline")
    assert _check(commerce_path, tasks, ["incomplete"] * 2 + ["project"] * 2,
                  [3, 3, 3, 3]) == original
    (tmp_path / "api-offline").rename(api)
    assert not _check(commerce_path, tasks, ["project"] * 4, [6, 5, 3, 3])


def test_hook_upgrade_real_commit(tmp_path):
    exe = Path(sys.executable).parent / "memobank"
    env = dict(os.environ, PATH=str(exe.parent) + os.pathsep + os.environ["PATH"])

    def run(*cmd):
        return subprocess.run(cmd, check=True, cwd=tmp_path, env=env, text=True,
                              capture_output=True).stdout

    run("git", "init", "-q")
    run(exe, "init", "--target", ".", "--island", "example", "--slice", "umbrella=.")
    run(exe, "validate", ".", "--index", "docs/index.json")
    installed = tmp_path / ".git/hooks/pre-commit"
    versioned = tmp_path / "hooks/pre-commit"
    for hook in [installed, versioned]:
        hook.write_text("#!/bin/sh\n# memo-bank legacy\nexit 0\n")
    agents = tmp_path / "AGENTS.md"
    agents.write_text("custom instructions")
    versioned.write_bytes((ROOT / "hooks/pre-commit").read_bytes())
    run("make", "install-hooks")
    assert installed.read_bytes() == versioned.read_bytes()
    assert agents.read_text() == "custom instructions"
    doc = write_rule(tmp_path, "umbrella", "example", "src/a.py")
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src/a.py").touch()
    run("git", "add", ".")
    doc.write_text(doc.read_text().replace("a.py", "b.py"))
    run("git", "-c", "core.hooksPath=.git/hooks", "-c", "user.name=Test",
        "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
        "commit", "-qm", "test refreshed hook")
    index = json.loads(run("git", "show", "HEAD:docs/index.json"))
    assert [d["applies_to"] for d in index["docs"] if d["id"] == "example"] == [["src/a.py"]]
    assert "src/a.py" in run("git", "show", "HEAD:docs/specs/example.md")
    assert "src/b.py" in doc.read_text()

    # A custom hook delegates to the versioned script and must propagate failure.
    before = run("git", "rev-parse", "HEAD")
    versioned.rename(tmp_path / "hooks/memo-bank-pre-commit")
    installed.write_text('#!/bin/sh\necho custom >&2\n'
                         'sh "$(git rev-parse --show-toplevel)/hooks/memo-bank-pre-commit" || exit $?\n'
                         'exit 0\n')
    run("git", "add", "docs/specs/example.md")
    doc.write_text(doc.read_text().replace("b.py", "a.py"))
    blocked = subprocess.run(
        ["git", "-c", "core.hooksPath=.git/hooks", "-c", "user.name=Test",
         "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
         "commit", "-qm", "invalid staged spec"], cwd=tmp_path, env=env,
        capture_output=True, text=True)
    assert blocked.returncode != 0
    assert "custom" in blocked.stderr and "validator failed" in blocked.stderr
    assert run("git", "rev-parse", "HEAD") == before
