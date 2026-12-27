#!/usr/bin/env python3
"""Generate a synthetic corpus + source tree for the corpus-size A/B.

The point is to vary ONE thing — corpus size — while keeping the retrieval task
honest. Two design choices matter:

* spec ids deliberately do NOT mirror the paths they govern. Real corpora look
  like this (a spec called `hmac-protocol` governs `SignatureFilter.java`), and
  the earlier run's mirrored names handed plain grep an easy win.
* every spec is schema-valid and governs real files, so the validator and
  resolve_path behave exactly as they would on a hand-written corpus.
"""
from __future__ import annotations
import argparse, json, random, pathlib

DOMAINS = ["billing","ledger","routing","identity","catalog","dispatch","telemetry",
           "settlement","provisioning","reconciliation","messaging","scheduling"]
CONCEPTS = ["handshake","envelope","quorum","backpressure","idempotency","watermark",
            "lease","checkpoint","fanout","tombstone","shard","circuit"]
AREAS = ["core","adapters","api","workers","domain","infra"]

def spec_body(sid, domain, concept, paths):
    return f"""# {concept.title()} contract — {domain}

## Problem
{domain.title()} operations lose correctness when the {concept} is applied per-request
rather than per-session. Callers cannot observe the boundary, so retries silently
double-apply and reconciliation drifts.

## Contract
- Every {domain} mutation MUST carry a {concept} token minted at session start.
- The token MUST be validated before any state transition, never after.
- A rejected {concept} MUST fail closed and emit a single structured event.
- Consumers MAY cache a validated {concept} for the session lifetime, never beyond.

## Restrictions (admissibility)
- NEVER log the {concept} token, even truncated.
- NEVER derive a {concept} from client-supplied input.
- NEVER widen the {concept} scope to span two {domain} sessions.

## Open threads
- Whether {concept} rotation should be time- or volume-triggered.

## Code references
{chr(10).join('- `' + p + '`' for p in paths)}
"""

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True, type=pathlib.Path)
    ap.add_argument("--specs", type=int, default=120)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    root = a.target
    (root/"docs"/"specs").mkdir(parents=True, exist_ok=True)
    (root/"docs"/"state").mkdir(parents=True, exist_ok=True)
    (root/"docs"/"archive").mkdir(parents=True, exist_ok=True)

    manifest = []
    used = set()
    for i in range(a.specs):
        domain = DOMAINS[i % len(DOMAINS)]
        concept = CONCEPTS[(i // len(DOMAINS)) % len(CONCEPTS)]
        sid = f"{concept}-{domain}-{i:03d}"
        # governed paths live under an unrelated area name -> id does not mirror path
        area = AREAS[i % len(AREAS)]
        mod = f"{rng.choice(CONCEPTS)}{i:03d}"
        paths = [f"src/{area}/{mod}/service.py", f"src/{area}/{mod}/handler.py"]
        for p in paths:
            fp = root/p; fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(f'"""{area} module {mod}."""\n\n\ndef handle(request):\n'
                          f'    """Entry point for {domain} traffic."""\n    return request\n')
        (root/"docs"/"specs"/f"{sid}.md").write_text(
            "---\n"
            f"id: {sid}\nkind: spec\nsubproject: umbrella\n"
            f"title: {concept.title()} contract for {domain}\n"
            "owner: eval\nstatus: active\nlast_reviewed: 2026-01-15\n"
            "applies_to:\n" + "".join(f"  - {p}\n" for p in paths) +
            f"tags:\n  - {domain}\n  - {concept}\n  - contract\nrelated: []\nindexed: true\n"
            "---\n\n" + spec_body(sid, domain, concept, paths))
        manifest.append({"spec": sid, "path": paths[0], "domain": domain, "concept": concept})
        used.add(sid)

    (root/".island-slices.json").write_text(json.dumps(
        {"island":"evalcorpus","version":1,
         "slices":[{"name":"umbrella","root":"."}],
         "source_globs":["src/**"],
         "schema":"docs/specs/schema-frontmatter-v1.md"}, indent=2)+"\n")
    (root/"manifest.json").write_text(json.dumps(manifest, indent=2)+"\n")
    print(f"{len(manifest)} specs -> {root}")

if __name__ == "__main__":
    main()
