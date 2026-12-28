"""Small registries shared by the path, Git and MCP integration tests."""
import json
from pathlib import Path

import pytest

import memo_bank as mb


def write_rule(root, owner, name, pattern="**", status="active"):
    doc = root / "docs/specs" / f"{name}.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(f"""---
id: {name}
kind: spec
title: {name}
subproject: '{owner}'
owner: test
status: {status}
indexed: true
tags: [demo]
related: []
last_reviewed: 2026-01-01
applies_to: ['{pattern}']
---
## Contract
Contract for {owner} / {name}
""")
    return doc


def make_registry(base: Path, entries, **options):
    slices = []
    for name, root, parent in entries:
        (base / root / "docs").mkdir(parents=True, exist_ok=True)
        slices.append(dict(name=name, root=root, parent=parent))
    path = base / ".island-slices.json"
    path.write_text(json.dumps(dict(slices=slices, **options)))
    return path


@pytest.fixture
def commerce_path(tmp_path):
    base = tmp_path / "commerce"
    reg = make_registry(base, [
        ("checkout", "checkout", None), ("api", "checkout/api", "checkout"),
        ("refunds", "checkout/api/refunds", "api"), ("web", "checkout/web", "checkout"),
        ("catalog", "catalog", None)], environment_rules_root="../work", rules_root="policies")
    write_rule(tmp_path / "work", "@environment", "no-secrets")
    write_rule(base / "policies", "@island", "order-id")
    write_rule(base / "checkout", "checkout", "payment-attempt")
    write_rule(base / "checkout/api", "api", "validate-request")
    write_rule(base / "checkout/api/refunds", "refunds", "refund-reason")
    write_rule(base / "checkout/api/refunds", "refunds", "retry-id", "src/retry.py")
    return reg


@pytest.fixture
def commerce(commerce_path):
    return mb.load_federation(mb.parse_registry(commerce_path))
