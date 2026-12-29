#!/usr/bin/env python3
"""Memo-bank — a read-only MCP server over a git-native docs corpus.

Serves the corpus as an MCP tool surface. Read-only and stateless by design:
authoring stays in your editor and git; this only answers queries.

Surface (all eight tools live, in both single-corpus and federation mode):
    docs.list · docs.get · docs.get_section · docs.resolve_path
    docs.search_live · docs.search_archive · docs.resolve_term
    docs.compose_context

Markdown is authoritative. Both serving modes reload changed sources before
each request without writing to the project. The exception is a shared root
pinned by the registry's `memory_snapshot`: it is verified against the approved
commit at startup (see memory_snapshot.py) and then served from memory.

Search is SQLite FTS5 in memory (see search_index.py); nothing is written to disk.
Optional `--rerank jev` re-ranks docs.search_live semantically via TypeSafe's
API (see rerank.py); without it the server makes no network calls.

Deliberately out of scope: writes of any kind, and cross-corpus `related:`
resolution (each corpus validates independently).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import frontmatter
import yaml

import spec_sources
from project_config import MemorySnapshotConfigError, SliceRef, lineage, owner, parse_registry
from project_config import load as load_config
from search_index import Match, SearchIndex
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

LOG = logging.getLogger("memo-bank")

# ---------------------------------------------------------------------------
# Corpus loading
# ---------------------------------------------------------------------------

DOC_KINDS_LIVE = {"spec", "state"}
DOC_KIND_ARCHIVE = "archive"


@dataclass
class CorpusDoc:
    """A single doc registered in the memo-bank, sourced from one corpus."""
    id: str
    kind: str
    subproject: str
    title: str
    corpus_name: str        # which corpus (umbrella, server, frontend, game-app, ...)
    corpus_root: Path       # absolute path to the corpus root
    rel_path: str           # path RELATIVE to corpus_root
    applies_to: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    related: list[str] = field(default_factory=list)
    status: str | None = None
    owner: str | None = None
    indexed: bool = True
    last_reviewed: str | None = None
    valid_until: str | None = None
    metadata: dict = field(default_factory=dict, repr=False)
    body: str = field(default="", repr=False)

    @property
    def abs_path(self) -> Path:
        return self.corpus_root / self.rel_path

    def to_summary(self) -> dict[str, Any]:
        """Minimal projection for list / search responses."""
        return {
            "id": self.id,
            "kind": self.kind,
            "subproject": self.subproject,
            "title": self.title,
            "corpus": self.corpus_name,
            "path": self.rel_path,
            "tags": list(self.tags),
            "indexed": self.indexed,
            "status": self.status,
            "expired": is_expired(self, date.today()),
        }


def is_governing(doc: CorpusDoc) -> bool:
    return doc.kind in DOC_KINDS_LIVE and doc.indexed and doc.status == "active"


def is_expired(doc: CorpusDoc, today: date) -> bool:
    if not doc.valid_until:
        return False
    try:
        return today > date.fromisoformat(str(doc.valid_until))
    except ValueError:
        return True  # malformed dates also need review


@dataclass
class Corpus:
    """All docs across all configured corpora, addressable by id."""
    by_id: dict[str, CorpusDoc] = field(default_factory=dict)
    corpora: dict[str, Path] = field(default_factory=dict)  # name -> root
    terms: dict[str, list[dict[str, Any]]] = field(default_factory=dict)  # term -> entries

    signatures: dict[str, str] = field(default_factory=dict)
    strict_ids: bool = True
    _index: SearchIndex | None = field(default=None, repr=False, compare=False)

    def reload_if_stale(self) -> list[str]:
        changed = [name for name, root in self.corpora.items()
                   if corpus_signature(root) != self.signatures.get(name)]
        if changed:
            fresh = load_corpus(list(self.corpora.items()), self.strict_ids)
            self.by_id, self.terms, self.signatures = fresh.by_id, fresh.terms, fresh.signatures
            self._index = None
        return changed

    def index(self) -> SearchIndex:
        """Search over every loaded doc, built when first needed after a change."""
        if self._index is None:
            self._index = SearchIndex(self.docs())
        return self._index

    def docs(self) -> list[CorpusDoc]:
        return list(self.by_id.values())


class DuplicateIdError(ValueError):
    """Raised when two docs in one corpus load share an id — a corpus bug
    (silent overwrite at ingestion is the hazard the eval harness surfaced)."""


def _markdown_paths(root: Path):
    docs = root / "docs"
    for path in sorted(docs.rglob("*.md")):
        if not any(seg.startswith("_") for seg in path.relative_to(docs).parts[:-1]):
            yield path


def corpus_signature(root: Path) -> str:
    """Hash names and contents, including edits that preserve size and mtime."""
    import hashlib
    if not root.is_dir():
        raise FileNotFoundError(str(root))
    digest = hashlib.sha256()
    for path in sorted(set(_markdown_paths(root)).union(spec_sources.artifact_paths(root))):
        digest.update(str(path).encode("utf-8", "surrogateescape") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _load_terms(root: Path) -> list[dict[str, Any]]:
    """Terms for `root`, merged across every registered spec-source adapter.

    Which ecosystems are understood is NOT decided here — see spec_sources.py.
    A project keeping its vocabulary in haft, in the docs-native location, or in
    any other methodology is a matter of which adapters are registered, so
    supporting a new one never touches the engine."""
    return spec_sources.load_terms(root)


def _coerce_str_list(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, list):
        return [str(x) for x in v]
    return [str(v)]


def _doc_from_markdown(
    path: Path, corpus_name: str, corpus_root: Path
) -> CorpusDoc | None:
    doc = frontmatter.load(str(path))
    m = doc.metadata
    if not m.get("id") or not m.get("kind"):
        return None
    rel = path.relative_to(corpus_root).as_posix()
    return CorpusDoc(
        id=str(m["id"]),
        kind=str(m["kind"]),
        subproject=str(m.get("subproject") or corpus_name),
        title=str(m.get("title") or m["id"]),
        corpus_name=corpus_name,
        corpus_root=corpus_root,
        rel_path=rel,
        applies_to=_coerce_str_list(m.get("applies_to")),
        tags=_coerce_str_list(m.get("tags")),
        related=_coerce_str_list(m.get("related")),
        status=m.get("status"),
        owner=m.get("owner"),
        indexed=bool(m.get("indexed", True)),
        last_reviewed=m.get("last_reviewed"),
        valid_until=m.get("valid_until"), metadata=dict(m), body=doc.content,
    )


def load_corpus(corpora_arg: list[tuple[str, Path]],
                strict_ids: bool = True) -> Corpus:
    """Load all configured corpora into a single in-memory namespace.

    Take one in-memory snapshot of Markdown metadata and bodies. Generated
    indexes are for downstream consumers, never a source of live rules.

    strict_ids (default True): a duplicate id within one load is a HARD ERROR
    (DuplicateIdError), not a silent keep-first — silent overwrite at ingestion
    is a real corpus hazard (the eval harness surfaced it via colliding
    README.md files). Pass strict_ids=False to fall back to warn-and-keep-first.
    """
    corpus = Corpus(strict_ids=strict_ids)

    def add(d: CorpusDoc | None) -> int:
        if d is None:
            return 0
        if d.id in corpus.by_id:
            prior = corpus.by_id[d.id]
            if strict_ids:
                raise DuplicateIdError(
                    f"duplicate id '{d.id}': {prior.corpus_name}:{prior.rel_path} "
                    f"and {d.corpus_name}:{d.rel_path}")
            LOG.warning("duplicate id '%s'; keeping first (%s)", d.id, prior.rel_path)
            return 0
        corpus.by_id[d.id] = d
        return 1

    for name, root in corpora_arg:
        root = root.resolve()
        corpus.signatures[name] = corpus_signature(root)
        corpus.corpora[name] = root
        for e in _load_terms(root):
            corpus.terms.setdefault(e["term"], []).append({**e, "corpus": name})
        for path in _markdown_paths(root):
            add(_doc_from_markdown(path, name, root))
    return corpus


# ---------------------------------------------------------------------------
# Tool implementations (pure functions over Corpus)
# ---------------------------------------------------------------------------

def tool_list(
    corpus: Corpus, subproject: str | None = None, kind: str | None = None,
    include_archive: bool = False,
) -> list[dict[str, Any]]:
    """docs.list — return summaries for docs matching the filters."""
    out: list[dict[str, Any]] = []
    for d in corpus.docs():
        if not include_archive and d.kind == DOC_KIND_ARCHIVE:
            continue
        if subproject is not None and d.subproject != subproject:
            continue
        if kind is not None and d.kind != kind:
            continue
        out.append(d.to_summary())
    out.sort(key=lambda s: (s["kind"], s["subproject"], s["id"]))
    return out


def tool_get(corpus: Corpus, id: str) -> dict[str, Any]:
    """docs.get — return full doc {frontmatter, body, path, corpus}."""
    d = corpus.by_id.get(id)
    if d is None:
        return {"error": f"id '{id}' not found", "available_count": len(corpus.by_id)}
    return {
        "id": d.id,
        "kind": d.kind,
        "subproject": d.subproject,
        "title": d.title,
        "corpus": d.corpus_name,
        "path": d.rel_path,
        "expired": is_expired(d, date.today()),
        "frontmatter": dict(d.metadata),
        "body": d.body,
    }


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Convert a glob with `**` semantics into a compiled regex.

    Semantics:
        `**` (alone in a path segment) matches zero or more path segments.
        `*` matches any characters within one path segment (not /).
        `?` matches a single character (not /).
        All other characters match literally.
    """
    pattern = pattern.replace("\\", "/").lstrip("/")
    out: list[str] = []
    i = 0
    n = len(pattern)
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # ** — match zero or more path segments
                if i + 2 < n and pattern[i + 2] == "/":
                    out.append(r"(?:.*/)?")
                    i += 3
                else:
                    out.append(r".*")
                    i += 2
            else:
                # single * — match within one segment (not /)
                out.append(r"[^/]*")
                i += 1
        elif c == "?":
            out.append(r"[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def _glob_matches(pattern: str, target: str) -> bool:
    """Match a doc.applies_to glob against a target POSIX path."""
    target = target.replace("\\", "/").lstrip("/")
    try:
        return _glob_to_regex(pattern).match(target) is not None
    except re.error:
        return False


def _specificity(pattern: str) -> tuple[int, int, int]:
    """Score a glob pattern by specificity. Higher = more specific.

    Components:
      (required_segments, literal_chars, -wildcard_penalty)
    """
    pattern = pattern.replace("\\", "/")
    segs = [s for s in pattern.split("/") if s]
    literal = sum(len(s) for s in segs if "*" not in s and "?" not in s)
    wildcards = sum(s.count("*") + s.count("?") + s.count("[") for s in segs)
    # A recursive wildcard can consume zero segments, so adds no depth.
    return (sum(s != "**" for s in segs), literal, -wildcards)


def _best_match(patterns: list[str], path: str) -> str | None:
    matching = sorted(p for p in patterns if _glob_matches(p, path))
    return max(matching, key=_specificity, default=None)


def tool_resolve_path(corpus: Corpus, path: str) -> list[dict[str, Any]]:
    """docs.resolve_path — return docs whose applies_to globs match `path`.

    Results are ordered by specificity of the matching glob (most specific
    first); within the same specificity, by subproject + id for stable order.
    """
    matches: list[tuple[tuple[int, int, int], CorpusDoc, str]] = []
    norm = path.replace("\\", "/").lstrip("/")
    for d in corpus.docs():
        if not is_governing(d):
            continue
        pattern = _best_match(d.applies_to, norm)
        if pattern is not None:
            matches.append((_specificity(pattern), d, pattern))
    matches.sort(key=lambda t: (
        -t[0][0], -t[0][1], -t[0][2], t[1].subproject, t[1].id
    ))
    return [
        {**d.to_summary(), "matched_glob": pat}
        for (_score, d, pat) in matches
    ]


# ---------------------------------------------------------------------------
# Incremental-load core — the rungs that deliver "load just enough, not at
# once" — the incremental-load ladder:
#   get_section   one H2 slice of one doc          (rung 1)
#   search_live   find by content, hot corpus      (rung 3, archive excluded)
#   search_archive find by content, cold corpus    (rung 3, archive only)
#   compose_context budget-bounded assembly         (rung 4, the capstone)
# All model-independent: full-text ranking (search_index.py) + a char/4 token
# estimate, no embeddings.
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"[a-z0-9]+")


def _load_body(d: CorpusDoc) -> str:
    return d.body


# A Markdown code fence; a backtick fence has no other backtick on its line.
_FENCE_RE = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})")


def _split_sections(body: str, skip_fences: bool = False) -> list[tuple[str, str]]:
    """Split a markdown body into (heading, section_text) by H2 ('## ').

    Content before the first H2 is returned under heading '' (preamble).
    The H1 title line is treated as preamble. Section_text includes the
    heading line, so a returned section is a self-contained block.
    With skip_fences, a '## ' line inside a code fence does not split.
    """
    fence = ""
    lines = body.splitlines(keepends=True)
    sections: list[tuple[str, list[str]]] = [("", [])]
    for ln in lines:
        if skip_fences and (mark := _FENCE_RE.match(ln)):
            if not fence:
                fence = mark[1]
            elif mark[1].startswith(fence) and not ln.strip().strip(fence[0]):
                fence = ""
        if ln.startswith("## ") and not fence:
            sections.append((ln[3:].strip(), [ln]))
        else:
            sections[-1][1].append(ln)
    return [(h, "".join(buf).strip()) for h, buf in sections if "".join(buf).strip()]


def _estimate_tokens(text: str) -> int:
    """Model-independent token estimate. ~4 chars/token, floor 1."""
    return max(1, len(text) // 4)


def _tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def tool_get_section(corpus: Corpus, id: str, section: str) -> dict[str, Any]:
    """docs.get_section — one H2 section of one doc (rung 1).

    Matching is case-insensitive; exact heading first, then prefix/substring.
    On miss, returns the available section headings so the caller can pick —
    itself an incremental step rather than a dead end."""
    d = corpus.by_id.get(id)
    if d is None:
        return {"error": f"id '{id}' not found"}
    body = _load_body(d)
    if body is None:
        return {"error": f"failed to read {d.abs_path}"}
    sections = _split_sections(body)
    want = section.strip().lower()
    exact = [(h, t) for h, t in sections if h.lower() == want]
    loose = [(h, t) for h, t in sections if want and want in h.lower()]
    hit = (exact or loose)
    if not hit:
        return {
            "id": id, "section": section, "found": False,
            "available_sections": [h for h, _ in sections if h],
        }
    heading, text = hit[0]
    return {
        "id": id, "corpus": d.corpus_name, "title": d.title,
        "section": heading, "found": True, "expired": is_expired(d, date.today()),
        "body": text, "tokens": _estimate_tokens(text),
    }


def _summary(m: Match) -> dict[str, Any]:
    """A search result: a POINTER with its score and matching lines, never the
    body, so search itself stays incremental."""
    return {**m.doc.to_summary(), "score": m.score, "snippet": m.excerpt}


def _live(subproject: str | None, kind: str | None):
    """Which docs docs.search_live may return."""
    return lambda d: (is_governing(d) and subproject in (None, d.subproject)
                      and kind in (None, d.kind))


def _archived(subproject: str | None, feature: str | None):
    """Which docs docs.search_archive may return."""
    wanted = (feature or "").lower()
    return lambda d: (d.kind == DOC_KIND_ARCHIVE and subproject in (None, d.subproject)
                      and wanted in f"{d.id} {d.title}".lower())


def _left_out(index: SearchIndex, query: str, subproject: str | None, kind: str | None,
              matches: list[Match]) -> dict[str, Any]:
    """What docs.search_live found but does not return as results: up to three
    drafts, and how many archive docs match at least as well as the last of its
    `matches` (all that match, when it has none)."""
    def draft(d: CorpusDoc) -> bool:
        return (d.kind in DOC_KINDS_LIVE and d.indexed and d.status == "draft"
                and subproject in (None, d.subproject) and kind in (None, d.kind))

    return {
        "drafts": [{**_summary(m), "note": "draft: not approved, not a rule"}
                   for m in index.search(query, draft, limit=3)],
        "archive_matches": index.count(query, _archived(subproject, None),
                                       matches[-1].score if matches else 0.0),
    }


def _search_live(index: SearchIndex, query: str, subproject: str | None,
                 kind: str | None) -> dict[str, Any]:
    matches = index.search(query, _live(subproject, kind))
    return {"results": [_summary(m) for m in matches],
            **_left_out(index, query, subproject, kind, matches)}


def tool_search_live(corpus: Corpus, query: str, subproject: str | None = None,
                     kind: str | None = None) -> dict[str, Any]:
    """docs.search_live — content search over HOT docs (specs + state). Archive
    and drafts are never results; the answer says when they match."""
    return _search_live(corpus.index(), query, subproject, kind)


def tool_search_archive(corpus: Corpus, query: str, feature: str | None = None,
                        subproject: str | None = None) -> list[dict[str, Any]]:
    """docs.search_archive — content search over COLD archive only."""
    return [_summary(m) for m in corpus.index().search(query, _archived(subproject, feature))]


def _compose_candidates(corpus: Corpus, question: str | None, path: str | None,
                        tags: list[str] | None) -> list[CorpusDoc]:
    """Gather candidate docs for composition, in precedence order:
    path matches (closest-wins) → tag intersection → question search.
    Dedupe preserving first occurrence."""
    ordered: list[str] = []
    if path:
        for s in tool_resolve_path(corpus, path):
            ordered.append(s["id"])
    if tags:
        tagset = {t.lower() for t in tags}
        for d in corpus.docs():
            if is_governing(d) and tagset & {t.lower() for t in d.tags}:
                ordered.append(d.id)
    if question:
        for m in corpus.index().search(question, is_governing):
            ordered.append(m.doc.id)
    seen: set[str] = set()
    out: list[CorpusDoc] = []
    for did in ordered:
        if did in seen or did not in corpus.by_id:
            continue
        seen.add(did)
        out.append(corpus.by_id[did])
    return out


COMPOSE_PURPOSES = ("general", "edit")
# The H2 headings an edit bundle leads with, in delivery order.
EDIT_HEADINGS = (("contract",), ("restrictions", "restrictions (admissibility)"))


def _unknown_purpose(purpose: Any) -> dict[str, Any]:
    return {"error": f"unknown purpose {purpose!r}: use 'general' or 'edit'"}


def tool_compose_context(corpus: Corpus, question: str | None = None,
                         path: str | None = None, tags: list[str] | None = None,
                         budget_tokens: int = 8000,
                         purpose: str = "general") -> dict[str, Any]:
    """docs.compose_context — the capstone (rung 4).

    Assemble a question-scoped context bundle under a token budget: one chosen
    section per candidate doc (the question-relevant section, else the first
    substantive section), added in precedence order until the budget is hit,
    plus first-degree `related:` POINTERS. If not even the top candidate's
    chosen section fits, degrade to a precedence-ranked ID list — NEVER a
    mid-section truncation, NEVER a whole-corpus dump.

    With purpose="edit" each doc contributes its whole Contract, then its whole
    Restrictions, and `references` lists every doc governing `path`."""
    if purpose not in COMPOSE_PURPOSES:
        return _unknown_purpose(purpose)
    candidates = _compose_candidates(corpus, question, path, tags)
    answer = _assemble(candidates, question, path, tags, budget_tokens, purpose)
    if purpose == "edit" and path:
        answer["references"] = tool_resolve_path(corpus, path)
    return answer


def _assemble(candidates, question, path, tags, budget_tokens, purpose="general"):
    if not candidates:
        return {"mode": "id_list", "query": {"question": question, "path": path,
                "tags": tags}, "budget_tokens": budget_tokens,
                "candidates": [], "reason": "no candidates matched"}

    qterms = set(_tokenize(question)) if question else set()

    def choose_sections(d: CorpusDoc) -> list[tuple[str, str]]:
        body = _load_body(d) or ""
        secs = _split_sections(body)
        if purpose == "edit":
            whole = _split_sections(body, skip_fences=True)
            rules = [(h, t) for headings in EDIT_HEADINGS
                     for h, t in whole if h.lower() in headings]
            if rules:
                return rules
        named = [(h, t) for h, t in secs if h] or secs
        if qterms:
            return [max(named, key=lambda ht: len(qterms & set(_tokenize(ht[1]))))]
        return [named[0]]

    assembled: list[dict[str, Any]] = []
    related: list[dict[str, str]] = []
    omitted: list[str] = []
    used = 0
    overflow = False
    for d in candidates:
        if overflow:
            omitted.append(d.id)
            continue
        delivered = False
        for heading, text in choose_sections(d):
            cost = _estimate_tokens(text)
            if used + cost > budget_tokens:
                overflow = True
                omitted.append(d.id)
                break
            used += cost
            delivered = True
            assembled.append({"id": d.id, "corpus": d.corpus_name, "title": d.title,
                              "section": heading, "body": text, "tokens": cost,
                              "expired": is_expired(d, date.today())})
        for ref in d.related if delivered else []:
            if ref not in {r["ref"] for r in related}:
                related.append({"ref": ref})

    if not assembled:
        return {"mode": "id_list",
                "query": {"question": question, "path": path, "tags": tags},
                "budget_tokens": budget_tokens,
                "candidates": [d.id for d in candidates],
                "reason": "top candidate section exceeds budget; fetch individually"}

    return {"mode": "assembled",
            "query": {"question": question, "path": path, "tags": tags},
            "budget_tokens": budget_tokens, "used_tokens": used,
            "sections": assembled, "related": related,
            "omitted_for_budget": omitted}


def tool_resolve_term(corpus: Corpus, term: str,
                      subproject: str | None = None) -> dict[str, Any]:
    """docs.resolve_term — ground a term in the project's bounded context
    BEFORE acting on it. Returns term-map definition(s) + the docs that
    reference it (tags or body mention) + a verdict.

    verdict: resolved (>=1 definition) | ambiguous (>1, differing domains) |
    absent (no definition; reports any doc usages so the gap is visible)."""
    key = term.strip().lower()
    defs = [e for t, entries in corpus.terms.items() if t.lower() == key
            for e in entries]
    qtok = {key} | set(_tokenize(term))
    referencing: list[dict[str, Any]] = []
    for d in corpus.docs():
        if subproject is not None and d.subproject != subproject:
            continue
        tag_hit = any(key == t.lower() or key in t.lower() for t in d.tags)
        body = _load_body(d) or ""
        body_hit = key in body.lower() or bool(qtok & set(_tokenize(body)))
        if tag_hit or body_hit:
            referencing.append({**d.to_summary(),
                                "where": "tags" if tag_hit else "body"})
    referencing.sort(key=lambda r: (r["kind"], r["subproject"], r["id"]))
    if not defs:
        verdict = "absent"
    elif len({(e.get("domain") or "") for e in defs}) > 1:
        verdict = "ambiguous"
    else:
        verdict = "resolved"
    return {"term": term, "verdict": verdict,
            "definitions": [{"definition": e["definition"], "domain": e.get("domain"),
                             "corpus": e.get("corpus")} for e in defs],
            "referencing_docs": referencing}


# ---------------------------------------------------------------------------
# Federation (umbrella slice only) — fan-out + merge across slices.
# federation-poc-claude-code-271d0fd0
#
# INVARIANT (dumb federation): this layer does fan-out + merge + schema-version
# check ONLY. No caching, no request shaping, no rate limiting, no query
# rewriting. Each of those is a separate future decision, not a quiet accretion.
#
# PoC seam: a "slice" is loaded here by reading its corpus from the local
# filesystem (one Corpus per slice). When slices become independently deployed
# MCP endpoints, swap `_load_slice` for an MCP client call — the merge logic,
# partial-status handling, and tool surface above this line do not change.
# ---------------------------------------------------------------------------

@dataclass
class Federation:
    """The umbrella slice's view of every slice in the island."""
    slices: dict[str, Corpus] = field(default_factory=dict)   # name -> loaded
    unreachable: list[str] = field(default_factory=list)       # names that failed
    refs: list["SliceRef"] = field(default_factory=list)       # for reload
    signatures: dict[str, str] = field(default_factory=dict)   # name -> sig
    # Verified against an approved commit at startup and held for the session:
    # never read from disk again, so a later edit cannot be served as reviewed.
    pinned: dict[str, Corpus] = field(default_factory=dict)
    _index: SearchIndex | None = field(default=None, repr=False, compare=False)

    def reload_if_stale(self) -> list[str]:
        """Quarantine failed sources and retry them even if old bytes return."""
        changed = []
        for ref in self.refs:
            if ref.name in self.pinned:
                continue
            try:
                if ref.shared and not (ref.root / "docs").is_dir():
                    raise FileNotFoundError(str(ref.root / "docs"))
                if ref.name in self.signatures and self.signatures[ref.name] == corpus_signature(ref.root):
                    continue
                fresh = _load_slice(ref)
                self.slices[ref.name] = fresh
                self.signatures[ref.name] = fresh.signatures[ref.name]
                if ref.name in self.unreachable:
                    self.unreachable.remove(ref.name)
                changed.append(ref.name)
            except Exception as exc:
                if ref.name not in self.unreachable:
                    LOG.warning("slice %s unavailable: %s", ref.name, exc)
                    self.unreachable.append(ref.name)
                    changed.append(ref.name)
                self.slices.pop(ref.name, None)
                self.signatures.pop(ref.name, None)
        if changed:
            self._index = None
        return changed

    def index(self) -> SearchIndex:
        """One search over every loaded doc of every source, so scores from
        different sources can be compared. Built when first needed after a change."""
        if self._index is None:
            self._index = SearchIndex([d for c in self.slices.values() for d in c.docs()])
        return self._index


def _load_slice(ref: SliceRef) -> Corpus:
    """PoC: load a slice's corpus from the local filesystem.

    This is the single seam to swap for an MCP client call when slices become
    independently deployed endpoints. Everything downstream is transport-agnostic.
    """
    return load_corpus([(ref.name, ref.root)])


def load_federation(registry: list[SliceRef],
                    pinned: dict[str, Corpus] | None = None) -> Federation:
    """`pinned` maps a source name to its already verified corpus (see
    memory_snapshot.py); every other source is read from disk and hot-reloaded."""
    fed = Federation(refs=list(registry), pinned=dict(pinned or {}))
    fed.slices.update(fed.pinned)
    fed.reload_if_stale()
    return fed


def _slice_status(fed: Federation) -> list[dict[str, Any]]:
    ok = [{"slice": n, "status": "ok", "docs": len(c.by_id)}
          for n, c in sorted(fed.slices.items())]
    down = [{"slice": n, "status": "unreachable"}
            for n in sorted(fed.unreachable)]
    return ok + down


def _envelope(fed: Federation, results: Any) -> dict[str, Any]:
    """Wrap a federated result with slice_status + partial flag.

    `partial: true` whenever any slice is unreachable — the caller must never
    mistake an incomplete cross-corpus answer for a complete one.
    """
    return {
        "results": results,
        "slice_status": _slice_status(fed),
        "partial": bool(fed.unreachable),
    }


def fed_list(fed: Federation, subproject: str | None = None,
             kind: str | None = None, include_archive: bool = False
             ) -> dict[str, Any]:
    """Keep distinct sources even when they use the same local ID."""
    merged = [d for c in fed.slices.values()
              for d in tool_list(c, subproject, kind, include_archive)]
    merged.sort(key=lambda d: (d["kind"], d["subproject"], d["id"], d["corpus"]))
    return _envelope(fed, merged)


def _read(fed: Federation, id: str, corpus: str | None, section: str | None) -> dict:
    sources = [name for name, c in fed.slices.items()
               if (corpus is None or name == corpus) and id in c.by_id]
    if len(sources) > 1:
        result = {"error": "ambiguous_id", "corpora": sources}
    elif not sources:
        result = {"error": f"id '{id}' not found"}
    else:
        selected = fed.slices[sources[0]]
        result = (tool_get(selected, id) if section is None
                  else tool_get_section(selected, id, section))
    return {**result, "slice_status": _slice_status(fed),
            "partial": bool(fed.unreachable) if corpus is None else corpus in fed.unreachable}


def fed_get(fed: Federation, id: str, corpus: str | None = None) -> dict:
    return _read(fed, id, corpus, None)


def fed_get_section(fed: Federation, id: str, section: str,
                    corpus: str | None = None) -> dict:
    return _read(fed, id, corpus, section)


def _target(refs: list[SliceRef], path: str, selected: str | None):
    projects = [r for r in refs if not r.shared]
    relative = Path(path.replace(chr(92), "/"))
    if relative.is_absolute() or ".." in relative.parts:
        return None, None
    if selected is not None:
        return next((r for r in projects if r.name == selected), None), relative.as_posix()
    if projects and (base := projects[0].registry_root):
        target = owner(refs, base / relative)
        if target is not None and not target.shared:
            return target, (base / relative).relative_to(target.root).as_posix()
    if len(projects) == 1:
        return projects[0], relative.as_posix()
    return None, None


def fed_resolve_path(fed: Federation, path: str, slice: str | None = None) -> dict:
    """Match the receiving file against its branch, nearest source first."""
    target, rel = _target(fed.refs, path, slice)
    if target is None:
        return {**_envelope(fed, []), "error": "slice_required", "partial": True,
                "available_slices": [r.name for r in fed.refs if not r.shared]}
    chain = [r.name for r in fed.refs if r.shared] + lineage(fed.refs, target.name)
    missing = [name for name in chain if name not in fed.slices]
    matches = []
    for depth, name in reversed(list(enumerate(chain))):
        if name in missing:
            continue
        source = fed.slices[name]
        for hit in tool_resolve_path(source, rel):
            doc = source.by_id[hit["id"]]
            location = doc.abs_path
            if target.registry_root and location.is_relative_to(target.registry_root):
                location = location.relative_to(target.registry_root)
            matches.append({**hit, "document_path": location.as_posix(),
                            "inherited": name != target.name, "depth": depth})
    shared = {r.name for r in fed.refs if r.shared}
    if missing:
        coverage = "incomplete"
    elif any(hit["corpus"] not in shared for hit in matches):
        coverage = "project"
    else:
        coverage = "shared_only" if matches else "uncovered"
    return {**_envelope(fed, matches), "lineage": chain, "slice": target.name,
            "coverage": coverage, "partial": bool(missing), "unavailable": missing}


def fed_search_live(fed: Federation, query: str, subproject: str | None = None,
                    kind: str | None = None) -> dict[str, Any]:
    """Federated docs.search_live — one ranking over all slices."""
    answer = _search_live(fed.index(), query, subproject, kind)
    return {**_envelope(fed, None), **answer}


def search_live_reranked(ctx: "Corpus | Federation", reranker: Any, query: str,
                         subproject: str | None = None, kind: str | None = None
                         ) -> dict[str, Any]:
    """docs.search_live with semantic re-ranking (`memobank serve --rerank`).

    The best `reranker.shortlist` text matches are re-sorted by relevance. When
    fewer docs match, the shortlist is padded with the rest of the hot corpus, so
    a doc that shares no words with the query can still win — that is the
    vocabulary-mismatch case re-ranking exists for. A doc whose exact id was asked
    for stays first. If re-ranking fails, the plain text results come back, with
    `rerank.status: failed`."""
    import rerank  # local: the offline server never loads the network module
    shared = {r.name for r in ctx.refs if r.shared} if isinstance(ctx, Federation) else set()
    live = _live(subproject, kind)

    def keep(d: CorpusDoc) -> bool:  # shared rules never leave this machine
        return live(d) and d.corpus_name not in shared

    index = ctx.index()
    matches = index.search(query, keep, limit=reranker.shortlist)
    left_out = _left_out(index, query, subproject, kind, matches[:10])
    if len(matches) < reranker.shortlist:
        corpora = ctx.slices.values() if isinstance(ctx, Federation) else [ctx]
        found = {id(m.doc) for m in matches}
        rest = [d for c in corpora for d in c.docs() if keep(d) and id(d) not in found]
        rest.sort(key=lambda d: (d.subproject, d.id))
        matches += [Match(d, 0.0, "") for d in rest[:reranker.shortlist - len(matches)]]
    candidates = [(_summary(m), rerank.doc_card(m.doc.title, m.doc.tags, m.doc.body))
                  for m in matches]
    hits, meta = reranker.rerank(query, candidates, limit=len(candidates))
    if meta["status"] != "ok":  # text-search fallback: drop the zero-score padding
        hits = [h for h in hits if h["score"] > 0]
    wanted = query.strip().lower()
    hits = sorted(hits, key=lambda h: h["id"].lower() != wanted)[:10]
    if isinstance(ctx, Federation):
        if shared:
            meta["excluded_sources"] = sorted(shared)
            if not meta.get("governing_doc_found"):
                meta["governing_doc_found"] = None
        return {**_envelope(ctx, hits), **left_out, "rerank": meta}
    return {"results": hits, **left_out, "rerank": meta}


def fed_search_archive(fed: Federation, query: str, feature: str | None = None,
                       subproject: str | None = None) -> dict[str, Any]:
    """Federated docs.search_archive — one ranking of the archive over all slices."""
    return _envelope(fed, [_summary(m) for m in
                           fed.index().search(query, _archived(subproject, feature))])


def fed_compose_context(fed: Federation, question: str | None = None,
                        path: str | None = None, tags: list[str] | None = None,
                        budget_tokens: int = 8000, slice: str | None = None,
                        purpose: str = "general") -> dict:
    """Use the same branch and order as resolve_path, preserving source identity."""
    if purpose not in COMPOSE_PURPOSES:
        return _unknown_purpose(purpose)
    candidates = {}
    if path or slice is not None:
        scoped = fed_resolve_path(fed, path or ".", slice)
        if "error" in scoped:
            return scoped
        names = scoped["lineage"][::-1]
        hits = scoped.pop("results")
        scoped["references"] = hits if path else []
        if not path:
            scoped.pop("coverage")
        for hit in scoped["references"]:
            name, key = hit["corpus"], hit["id"]
            candidates[name, key] = fed.slices[name].by_id[key]
    else:
        scoped = {"partial": bool(fed.unreachable), "slice_status": _slice_status(fed)}
        names = list(fed.slices)
    sources = [fed.slices[n] for n in names if n in fed.slices]
    if tags:
        for c in sources:
            for d in _compose_candidates(c, None, None, tags):
                candidates.setdefault((d.corpus_name, d.id), d)
    if question:
        scope = set(names)
        for m in fed.index().search(question, lambda d: is_governing(d) and d.corpus_name in scope):
            candidates.setdefault((m.doc.corpus_name, m.doc.id), m.doc)
    return {**_assemble(list(candidates.values()), question, path, tags, budget_tokens,
                        purpose),
            **scoped}


def fed_resolve_term(fed: Federation, term: str,
                     subproject: str | None = None) -> dict[str, Any]:
    """Federated docs.resolve_term — union term-map definitions + referencing
    docs across slices."""
    defs: list[dict[str, Any]] = []
    seen_defs: set[tuple] = set()
    ref_by_id: dict[str, dict[str, Any]] = {}
    for corpus in fed.slices.values():
        r = tool_resolve_term(corpus, term, subproject)
        for d in r["definitions"]:
            sig = (d["definition"], d.get("domain"))
            if sig not in seen_defs:
                seen_defs.add(sig)
                defs.append(d)
        for rd in r["referencing_docs"]:
            ref_by_id.setdefault(rd["id"], rd)
    refs = sorted(ref_by_id.values(),
                  key=lambda r: (r["kind"], r["subproject"], r["id"]))
    verdict = ("absent" if not defs else
               "ambiguous" if len({(d.get("domain") or "") for d in defs}) > 1
               else "resolved")
    return {"term": term, "verdict": verdict, "definitions": defs,
            "referencing_docs": refs, "slice_status": _slice_status(fed),
            "partial": bool(fed.unreachable)}


FED_DISPATCH = {
    "docs.list": lambda fed, args: fed_list(fed, **args),
    "docs.get": lambda fed, args: fed_get(fed, **args),
    "docs.get_section": lambda fed, args: fed_get_section(fed, **args),
    "docs.search_live": lambda fed, args: fed_search_live(fed, **args),
    "docs.search_archive": lambda fed, args: fed_search_archive(fed, **args),
    "docs.resolve_path": lambda fed, args: fed_resolve_path(fed, **args),
    "docs.resolve_term": lambda fed, args: fed_resolve_term(fed, **args),
    "docs.compose_context": lambda fed, args: fed_compose_context(fed, **args),
}


# ---------------------------------------------------------------------------
# Stubs (returned with explicit "not implemented in v1" marker)
# ---------------------------------------------------------------------------

def stub(name: str, **received_args: Any) -> dict[str, Any]:
    return {
        "error": "not implemented in v1",
        "tool": name,
        "args_received": received_args,
        "v1_implemented": sorted(TOOL_DISPATCH),
    }


# ---------------------------------------------------------------------------
# MCP tool schemas (JSON Schema for input validation by the MCP client)
# ---------------------------------------------------------------------------

TOOLS: list[Tool] = [
    Tool(
        name="docs.list",
        description="List documents in the corpus, with optional filters by "
                    "subproject (umbrella, server, frontend, game-app) and "
                    "kind (spec, state). Archive entries excluded by default.",
        inputSchema={
            "type": "object",
            "properties": {
                "subproject": {"type": "string"},
                "kind": {"type": "string"},
                "include_archive": {"type": "boolean", "default": False},
            },
        },
    ),
    Tool(
        name="docs.get",
        description="Get a full document by its stable id (e.g. "
                    "'schema-frontmatter-v1', 'auth-protocol'). Returns "
                    "frontmatter + body + path + corpus.",
        inputSchema={
            "type": "object",
            "required": ["id"],
            "properties": {"corpus": {"type": "string"}, "id": {"type": "string"}},
        },
    ),
    Tool(
        name="docs.get_section",
        description="Get a single H2 section of a doc by id + section heading "
                    "(rung 1 — load one slice, not the whole doc). On miss, "
                    "returns the available section headings to pick from.",
        inputSchema={
            "type": "object",
            "required": ["id", "section"],
            "properties": {"corpus": {"type": "string"},
                "id": {"type": "string"},
                "section": {"type": "string"},
            },
        },
    ),
    Tool(
        name="docs.search_live",
        description="Content search over the HOT corpus (active specs + state). "
                    "Returns up to ten ranked pointers, not bodies; `snippet` holds "
                    "up to three matching lines with their section names. RANKING "
                    "IS BY WORDS (no embeddings): English word forms match "
                    "('deploy' finds 'deployed') but synonyms and abbreviations do "
                    "not ('auth' misses 'authentication'), so FIRST add domain "
                    "synonyms and related terms — e.g. 'authentication' -> "
                    "'authentication auth login session HMAC signature OIDC JWT "
                    "token verification'. If unsure of the corpus's vocabulary, "
                    "call docs.list first and reuse its tags. A doc's exact id "
                    "comes first. Compare scores within one answer only. `drafts` "
                    "lists matching unapproved docs: they are not rules, so tell "
                    "the user one exists instead of following it. "
                    "`archive_matches` above 0 means docs.search_archive has "
                    "history on the topic.",
        inputSchema={
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "subproject": {"type": "string"},
                "kind": {"type": "string"},
            },
        },
    ),
    Tool(
        name="docs.search_archive",
        description="Content search over the COLD archive only — a distinct "
                    "tool from search_live (no include_archive flag). Returns "
                    "ranked pointers with matching lines, not bodies. Ranks by "
                    "words, like search_live. History explains; it does not govern.",
        inputSchema={
            "type": "object",
            "required": ["query"],
            "properties": {
                "query": {"type": "string"},
                "feature": {"type": "string"},
                "subproject": {"type": "string"},
            },
        },
    ),
    Tool(
        name="docs.resolve_path",
        description="Give a registry-relative path or slice plus slice-relative path. "
                    "Returns matching rules nearest first, including inherited rules, "
                    "with document_path and corpus. Pass corpus and id to docs.get.",
        inputSchema={
            "type": "object",
            "required": ["path"],
            "properties": {"slice": {"type": "string"}, "path": {"type": "string"}},
        },
    ),
    Tool(
        name="docs.resolve_term",
        description="Ground a term in the project's bounded context: returns "
                    "term-map definition(s) + docs that reference it + a verdict "
                    "(resolved / ambiguous / absent). Use before acting on a "
                    "vague/umbrella term.",
        inputSchema={
            "type": "object",
            "required": ["term"],
            "properties": {
                "term": {"type": "string"},
                "subproject": {"type": "string"},
            },
        },
    ),
    Tool(
        name="docs.compose_context",
        description="Assemble a question-scoped context bundle under a token "
                    "budget (rung 4): one chosen section per candidate in "
                    "precedence order (purpose='edit' differs, see below) + "
                    "first-degree related pointers. Degrades to a "
                    "precedence-ranked ID list if the top section won't fit or "
                    "nothing matched (check `reason`) — never a mid-section "
                    "truncation, never a whole-corpus dump. "
                    "Candidate matching is LEXICAL: phrase `question` with the "
                    "domain's actual terms (expand synonyms — auth/HMAC/OIDC, "
                    "not just 'authentication') so the right doc is gathered. "
                    "Before editing a file pass its `path` with purpose='edit': "
                    "each doc then gives its whole Contract and Restrictions, "
                    "nearest doc first. Only the H2 headings `Contract`, "
                    "`Restrictions` and `Restrictions (admissibility)` count "
                    "(case ignored); a doc with none of them gives one section "
                    "as in general mode. `references` lists every doc governing "
                    "the path; an id in `omitted_for_budget` has sections that "
                    "did not fit, so read that doc before editing (each one, if "
                    "the id is under more than one `corpus` in `references`).",
        inputSchema={
            "type": "object",
            "properties": {"slice": {"type": "string"},
                "question": {"type": "string"},
                "path": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "budget_tokens": {"type": "integer", "default": 8000},
                "purpose": {"type": "string", "enum": list(COMPOSE_PURPOSES),
                            "default": "general"},
            },
        },
    ),
]

RERANKED_SEARCH_DESCRIPTION = (
    "Content search over the HOT corpus (active specs + state). Returns up to "
    "ten ranked pointers, not bodies; `snippet` holds up to three matching lines "
    "with their section names. RANKING IS SEMANTIC: candidates are re-ranked by a relevance model, "
    "so ask in plain language — no synonym expansion needed. Each hit carries "
    "`relevance` (0-1). `rerank.governing_doc_found: false` means NO hot doc "
    "covers the topic: treat it as undocumented, not unconstrained, and do not "
    "adopt a low-relevance hit as the governing spec. If `rerank.status` is "
    "`failed` (governing_doc_found is then null), results are ranked by words: "
    "expand the query with domain synonyms and retry. `drafts` lists matching "
    "unapproved docs: they are not rules, so tell the user one exists instead of "
    "following it. `archive_matches` above 0 means docs.search_archive has "
    "history on the topic.")


def with_reranked_search(tools: list[Tool], dispatch: dict, reranker: Any
                         ) -> tuple[list[Tool], dict]:
    """The tool surface and dispatch for `serve --rerank`: docs.search_live is
    re-ranked and its description tells the agent how to read the result."""
    tools = [Tool(name=t.name, description=RERANKED_SEARCH_DESCRIPTION,
                  inputSchema=t.inputSchema) if t.name == "docs.search_live" else t
             for t in tools]
    dispatch = {**dispatch, "docs.search_live":
                lambda ctx, args: search_live_reranked(ctx, reranker, **args)}
    return tools, dispatch


def _direct(corpus, args, tool, selector):
    """Direct mode has no implicit ancestors. Honor explicit source selectors."""
    options = dict(args)
    name = options.pop(selector, None)
    if name is not None:
        if name not in corpus.corpora:
            return {"error": "unknown corpus"}
        corpus = Corpus(by_id={k: d for k, d in corpus.by_id.items() if d.corpus_name == name},
                        corpora={name: corpus.corpora[name]})
    return tool(corpus, **options)


TOOL_DISPATCH = {
    "docs.list": lambda corpus, args: tool_list(corpus, **args),
    "docs.get": lambda corpus, args: _direct(corpus, args, tool_get, "corpus"),
    "docs.get_section": lambda corpus, args: _direct(corpus, args, tool_get_section, "corpus"),
    "docs.search_live": lambda corpus, args: tool_search_live(corpus, **args),
    "docs.search_archive": lambda corpus, args: tool_search_archive(corpus, **args),
    "docs.resolve_path": lambda corpus, args: _direct(corpus, args, tool_resolve_path, "slice"),
    "docs.resolve_term": lambda corpus, args: tool_resolve_term(corpus, **args),
    "docs.compose_context": lambda corpus, args: _direct(corpus, args, tool_compose_context, "slice"),
}


# ---------------------------------------------------------------------------
# MCP wiring
# ---------------------------------------------------------------------------

def build_server(ctx: Any, dispatch: dict | None = None,
                 tools: list[Tool] | None = None) -> Server:
    """Build the MCP server over `ctx` (a Corpus for slice mode, a Federation
    for federation mode), routing implemented tools through `dispatch`.

    Defaults to TOOL_DISPATCH (slice mode) so existing callers keep working;
    federation mode passes FED_DISPATCH.
    """
    if dispatch is None:
        dispatch = TOOL_DISPATCH
    if tools is None:
        tools = TOOLS
    server = Server("memo-bank")

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return tools

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any] | None) -> list[TextContent]:
        args = arguments or {}
        # Lazy reload: pick up corpus changes without a restart (federation).
        reload_fn = getattr(ctx, "reload_if_stale", None)
        if callable(reload_fn):
            try:
                changed = reload_fn()
                if changed:
                    LOG.info("reloaded stale slices before %s: %s", name, changed)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("reload check failed: %s", exc)
                return [TextContent(type="text", text=json.dumps(
                    {"error": str(exc), "partial": True}))]
        impl = dispatch.get(name)
        try:
            if impl is not None:
                result = impl(ctx, args)
            else:
                result = stub(name, **args)
        except TypeError as exc:
            result = {"error": f"invalid args for {name}: {exc}",
                      "args_received": args}
        except Exception as exc:  # noqa: BLE001
            result = {"error": f"{type(exc).__name__}: {exc}"}
        return [TextContent(type="text",
                            text=json.dumps(result, indent=2, default=str))]

    return server


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_corpus_arg(value: str) -> tuple[str, Path]:
    if "=" not in value:
        raise argparse.ArgumentTypeError(
            f"--corpus must be NAME=PATH, got: {value!r}")
    name, _, path = value.partition("=")
    if not name or not path:
        raise argparse.ArgumentTypeError(
            f"--corpus must be NAME=PATH with both parts, got: {value!r}")
    return (name.strip(), Path(path.strip()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--corpus", action="append", type=parse_corpus_arg, default=[],
        metavar="NAME=PATH",
        help="Slice mode: serve a single corpus. Example: "
             "--corpus server=/repos/my-service")
    parser.add_argument(
        "--federation", metavar="REGISTRY.json", type=Path, default=None,
        help="Federation mode (umbrella slice): fan out across the slices "
             "listed in the .island-slices.json registry and merge results.")
    parser.add_argument(
        "--log-level", default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    parser.add_argument(
        "--list-tools", action="store_true",
        help="Print the registered tool surface and exit (smoke test).")
    parser.add_argument(
        "--rerank", choices=["off", "jev"], default="off",
        help="Semantic re-ranking for docs.search_live. 'jev' sends each search "
             "query and the shortlisted hot docs' text to TypeSafe's API "
             "(needs TYPESAFE_API_KEY). Default: off — nothing leaves the machine.")
    parser.add_argument("--rerank-shortlist", type=int, default=20, metavar="N",
                        help="Docs re-ranked per search, one API call each (default 20).")
    parser.add_argument("--rerank-threshold", type=float, default=0.5, metavar="P",
                        help="Top relevance below P reports governing_doc_found: "
                             "false (default 0.5).")
    parser.add_argument("--rerank-model", default="jev-latest",
                        help="TypeSafe model id (default jev-latest).")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        stream=sys.stderr,
    )

    if args.federation and args.corpus:
        LOG.error("pass either --federation OR --corpus, not both")
        return 2

    reranker = None
    if args.rerank == "jev":
        import rerank
        try:
            reranker = rerank.from_env(shortlist=args.rerank_shortlist,
                                       threshold=args.rerank_threshold,
                                       model=args.rerank_model)
        except (rerank.RerankError, ValueError) as exc:
            LOG.error("%s", exc)
            return 2
        LOG.warning("rerank=jev: search queries and shortlisted hot-doc text "
                    "(title, tags, first %d chars) are sent to %s",
                    rerank.BODY_CHARS, rerank.ENDPOINT)

    def surface(dispatch: dict) -> tuple[list[Tool], dict]:
        return with_reranked_search(TOOLS, dispatch, reranker) if reranker else (TOOLS, dispatch)

    if args.federation:
        try:
            config = load_config(args.federation)
        except MemorySnapshotConfigError as exc:
            LOG.error("shared memory snapshot refused, not serving: %s", exc)
            return 1
        pinned = {}
        if config.memory_snapshot is not None:
            import memory_snapshot  # local: it imports this module
            try:
                verified, shared = memory_snapshot.verified_shared_corpus(config)
            except memory_snapshot.SnapshotError as exc:
                LOG.error("shared memory snapshot refused, not serving: %s", exc)
                return 1
            pinned[memory_snapshot.TRUNK] = shared
            LOG.info("shared memory verified at %s (content %s); held for this session",
                     verified["memory_commit"], verified["content_digest"])
        fed = load_federation(config.slices, pinned)
        LOG.info("memo-bank federation ready: %d slices ok, %d unreachable",
                 len(fed.slices), len(fed.unreachable))
        tools, dispatch = surface(FED_DISPATCH)
        if args.list_tools:
            for t in tools:
                marker = "" if t.name in dispatch else " [STUB]"
                print(f"{t.name}{marker}")
            return 0
        asyncio.run(_run_stdio(fed, dispatch, tools))
        return 0

    if not args.corpus:
        LOG.error("no corpora configured; pass --corpus NAME=PATH "
                  "or --federation REGISTRY.json")
        return 2

    corpus = load_corpus(args.corpus)
    LOG.info("memo-bank slice ready: %d docs across %d corpora",
             len(corpus.by_id), len(corpus.corpora))

    tools, dispatch = surface(TOOL_DISPATCH)
    if args.list_tools:
        for t in tools:
            stub_marker = " [STUB]" if t.name not in dispatch else ""
            print(f"{t.name}{stub_marker}")
        return 0

    asyncio.run(_run_stdio(corpus, dispatch, tools))
    return 0


async def _run_stdio(ctx: Any, dispatch: dict, tools: list[Tool] | None = None) -> None:
    server = build_server(ctx, dispatch, tools)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    sys.exit(main())
